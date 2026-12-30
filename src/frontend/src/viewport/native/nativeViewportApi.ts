// The three.js-free viewport behind the viewport interface (viewport/api/viewportApi.ts).
import {type CameraView} from "@/layout/coreCommandIds";
import {namedViewDirection} from "@/utils/camera/namedViewDirection";
import {downloadCanvas} from "@/utils/downloadCanvas";
import {matrixProjector} from "@/utils/scene/fea/labelPlacement";
import {modelBox, type ObjectRef, type ViewportApi} from "@/viewport/api/viewportApi";
import type {BillboardLayer} from "@/viewport/api/billboards";
import {createNativeBillboardLayer} from "./nativeBillboards";
import type {OverlayLayer} from "@/viewport/api/overlayLayer";
import {createNativeOverlayLayer} from "./nativeOverlays";
import type {ImageLayer} from "@/viewport/api/imageLayer";
import {createNativeImageLayer} from "./nativeImages";
import {KeySet, nativeObjectsInBox, nativeObjectsInScreenRect, nativeSelectionBounds} from "./nativeBoxSelection";
import {objectKey, splitObjectKey, type NativeScene} from "./nativeScene";
import {withNativeHistory} from "./nativeViewportHistory";
import {hexLinear} from "@/state/appearanceStore";
import {parseHexColor} from "@/viewport/api/objectColors";
import {fadeOpacity} from "@/viewport/api/objectFade";

/** One key press orbits by this much, and pans by this fraction of the view: as on the three.js viewport. */
const ORBIT_STEP_RAD = (15 * Math.PI) / 180;
const PAN_STEP_FRACTION = 0.1;
const MOVE_SECONDS = 0.25;
/** A screenshot's size, as the three.js viewport's. */
const SCREENSHOT_WIDTH = 1920;
const SCREENSHOT_HEIGHT = 1080;

export function createNativeViewportApi(scene: NativeScene): ViewportApi {
    const layers = new Map<string, BillboardLayer>();
    const overlayLayers = new Map<string, OverlayLayer>();
    const imageLayers = new Map<string, ImageLayer>();
    // The scene knows an object by one key made of its model and its id.
    const own = (refs: Iterable<ObjectRef>): string[] => Array.from(refs, (r) => objectKey(r.model, r.id));
    // Each call that changes the selection or what is hidden is one undo step (./nativeViewportHistory.ts).
    return withNativeHistory(scene, {
        kind: "native",
        // Every feature: the renderer's camera projects orthographically too (NativeScene follows the
        // projection setting), and the billboards are sized and clicked for either projection.
        // Plugin scene annotations are three.js objects, mounted on the three.js viewport alone.
        unavailable: (feature) =>
            feature === "scene-annotations" ? "Annotation lines and labels from plugins are not drawn in this view yet" : null,
        selectionCount: () => scene.selectionSize,
        selection: () => scene.selectedIds.map(splitObjectKey),
        selectionToken: () => scene.selectionVersion,
        onSelectionChange: (listener) => {
            scene.onSelection.add(listener);
            return () => void scene.onSelection.delete(listener);
        },
        setSelection: (refs, options) => {
            // What this viewport found itself (a box's objects) already has the scene's keys.
            const selected = scene.setSelection(refs instanceof KeySet ? refs.keys : own(refs), options?.add);
            options?.within?.();
            return selected;
        },
        clearSelection: () => scene.select(null),
        hide: (refs) => scene.setHiddenMany(own(refs), true),
        show: (refs) => scene.setHiddenMany(own(refs), false),
        isolate: (refs) => scene.isolate(own(refs)),
        // A colour per object, drawn as the colour of its segments in the renderer (NativeScene).
        setObjectColors: (refs, color) => {
            if (color !== null && parseHexColor(color) === null) return 0;
            return scene.setObjectColors(refs, color === null ? null : hexLinear(color));
        },
        objectColorCount: () => scene.objectColorCount,
        captureObjectColors: () => scene.captureObjectColors(),
        restoreObjectColors: (state) => scene.restoreObjectColors(state),
        // Marks: drawn as the colour of their segments too, over the selection's (NativeScene).
        setObjectMarks: (marks) => {
            const keyed = new Map<string, readonly [number, number, number]>();
            for (const [model, ids] of marks) {
                for (const [id, color] of ids) if (parseHexColor(color) !== null) keyed.set(objectKey(model, id), hexLinear(color));
            }
            scene.setObjectMarks(keyed);
        },
        // Fading: the faded objects are hidden segments of their instances, and drawn by a
        // translucent instance of the same geometry that draws only them (NativeScene).
        setObjectFade: (fade) => scene.setObjectFade(fade && {keep: fade.keep, opacity: fadeOpacity(fade.opacity)}),
        // Topology Output's Transparent view -- the SAME mechanism, its own ghost and its
        // own colour (the object's own, not a fixed fade grey; see NativeScene.writeTransparentGhost).
        setTransparentView: (view) => scene.setTransparentView(view && {keep: view.keep, opacity: fadeOpacity(view.opacity)}),
        results: {createResultMesh: (data, opts) => scene.createResultLayer(data, opts)},
        objectVisibility: () => (model, id) => {
            const key = objectKey(model, id);
            return scene.draws(key) ? (scene.isHidden(key) ? "hidden" : "shown") : null;
        },
        // Every model on screen is placed by the scene's one offset (viewport/api/sceneFrame).
        sourceOrigin: (sourceName) => (scene.hasSource(sourceName) ? scene.sceneOffset : null),
        unloadSource: (sourceName) => scene.unloadSource(sourceName),
        clearModels: () => scene.clearModels(),
        modelBounds: () => scene.modelBounds,
        onModelBoundsChange: (listener) => {
            scene.onBoundsChanged.add(listener);
            return () => void scene.onBoundsChanged.delete(listener);
        },
        saveScreenshot: (fileName = "screenshot.png") => {
            const picture = scene.capture(SCREENSHOT_WIDTH, SCREENSHOT_HEIGHT);
            if (picture) downloadCanvas(picture, fileName);
        },
        picture: (width, height) => scene.capture(width, height),
        // An export's frames: the WebGPU drawing buffer held at the export's size, each frame drawn
        // by the loop first (the clock's tracks, effects and overlays at the moment), then drawn
        // again and copied in one task.
        beginFrameCapture: (size) => {
            const [w, h] = size(scene.captureLimits());
            scene.beginCapture(w, h);
            let ended = false;
            return {
                width: w,
                height: h,
                capture: async (ctx, pose) => {
                    if (ended) return false;
                    if (pose) {
                        scene.setCameraPose([...pose.eye], [...pose.target], 0);
                        scene.setCameraFov(pose.fovDeg);
                    }
                    await scene.drawnFrame();
                    return scene.captureInto(ctx, w, h);
                },
                end: () => {
                    if (ended) return;
                    ended = true;
                    scene.endCapture();
                },
            };
        },
        measurer: () => import("./nativeMeasurer").then((m) => m.createNativeMeasurer(scene)),
        hideSelected: () => scene.hideSelected(),
        hideOthers: () => scene.hideOthers(),
        showAll: () => scene.showAll(),
        showComplement: () => scene.showComplement(),
        // The "Nothing is hidden" disabled reason for `core:show-complement` (and for a plugin's
        // own View-menu entry, feature-detected through `getCommand`): without this, `hasHidden?.()`
        // read undefined, so `core:show-complement` showed disabled on this viewport even with
        // something hidden.
        hasHidden: () => scene.anyHidden,
        hiddenIdsForModel: (model) => scene.hiddenIdsForModel(model),
        // One key per object: the hidden set counts each once.
        hiddenCount: () => scene.hiddenKeys.size,
        fitAll: () => scene.fit(MOVE_SECONDS),
        fitSelection: () => void scene.fitSelection(),
        setView: (view: CameraView) => scene.viewFrom(namedViewDirection(view)),
        resetCamera: () => scene.home(),
        cameraPose: () => scene.viewPose(),
        setCameraPose: (eye, target, roll) => scene.setCameraPose(eye, target, roll),
        setCameraFov: (fovDeg) => scene.setCameraFov(fovDeg),
        orbitStep: (right, up) => scene.orbitBy(right * ORBIT_STEP_RAD, up * ORBIT_STEP_RAD),
        panStep: (right, up) => scene.panBy(right * PAN_STEP_FRACTION, up * PAN_STEP_FRACTION),
        objectsCentre: (refs) => scene.objectsCentre(own(refs)),
        billboards: (name) => {
            let layer = layers.get(name);
            if (!layer) {
                const made = createNativeBillboardLayer(scene);
                layer = {...made, dispose: () => (layers.delete(name), made.dispose())};
                layers.set(name, layer);
            }
            return layer;
        },
        overlays: (name) => {
            let layer = overlayLayers.get(name);
            if (!layer) {
                const made = createNativeOverlayLayer(scene);
                layer = {...made, dispose: () => (overlayLayers.delete(name), made.dispose())};
                overlayLayers.set(name, layer);
            }
            return layer;
        },
        images: (name) => {
            let layer = imageLayers.get(name);
            if (!layer) {
                const made = createNativeImageLayer(scene);
                layer = {...made, dispose: () => (imageLayers.delete(name), made.dispose())};
                imageLayers.set(name, layer);
            }
            return layer;
        },
        // The renderer places the animated nodes of the loaded GLBs by time (NativeScene).
        modelAnimation: () => scene.modelAnimation,
        // A node is the instances that draw it and what hangs on it (NativeScene.modelNodes).
        modelNodes: (sourceName, names) => scene.modelNodes(sourceName, names),
        // Lights, emitters and emissive ramps applied from outside a model's file (NativeScene.applyEffects).
        drawsEffects: () => scene.drawsEffects,
        applyEffects: (spec, options) => scene.applyEffects(spec, options),
        // A sea, a sun with shadows and painted steel (NativeScene.applyPresentation).
        drawsPresentation: () => scene.drawsPresentation,
        applyPresentation: (spec) => scene.applyPresentation(spec),
        setOrbitPivot: (point) => scene.setOrbitPivot(point),
        fitBox: (min, max) => scene.fitBox([min[0], min[1], min[2], max[0], max[1], max[2]]),
        // Box selection, decided on each object's box (./nativeBoxSelection.ts says where that is coarser).
        objectsInBox: (box, mode) => nativeObjectsInBox(scene, box, mode),
        objectsInScreenRect: (rect, mode) => nativeObjectsInScreenRect(scene, rect, mode),
        selectionBounds: () => nativeSelectionBounds(scene),
        // The scene's boxes are of its world: every model is placed by the scene's one offset.
        selectionBoxes: () => {
            const offset = scene.sceneOffset;
            return scene.selectedObjects().map(({key, box, name, path}) => ({
                ...splitObjectKey(key),
                name,
                path,
                ...modelBox(box, [box[3], box[4], box[5]], offset),
            }));
        },
        projectToScreen: (world, count, out) => {
            const {view, proj, width, height} = scene.screenProjection();
            return matrixProjector(view, proj, width, height, 0)(world, count, out);
        },
        // A frame is drawn only when something changed, the camera included: every frame counts.
        onCameraChange: (listener) => {
            scene.onFrame.add(listener);
            return () => void scene.onFrame.delete(listener);
        },
        // Pre-draw step: fires after camera update and before render, so linked panes draw in the same frame.
        onCameraStep: (listener) => {
            scene.onBeforeDraw.add(listener);
            return () => void scene.onBeforeDraw.delete(listener);
        },
        // The renderer's own pick, in the frame last drawn: the object (null for a surface that is
        // none) and its point in the world. Asked on hover as well as on a click.
        surfaceAt: async (x, y) => {
            const view = scene.viewRect();
            const hit = await scene.pickHit(view.left + x, view.top + y);
            return hit ? {ref: hit.id ? splitObjectKey(hit.id) : null, world: hit.world} : null;
        },
        featureEdges: (ref) => scene.objectFeatureEdges(objectKey(ref.model, ref.id)),
        // For a tool that draws a three.js scene of its own through this viewport (the cell builder).
        cameraMatrices: () => scene.screenProjection(),
        elements: () => scene.elements,
        takePresses: (taker) => takePresses(scene, taker),
        setGroundGridHidden: (hidden) => scene.setGroundGridHidden(hidden),
        objectsNamed: (name) =>
            scene.objectsNamed(name).map(({key, box}) => ({ref: splitObjectKey(key), min: [box[0], box[1], box[2]], max: [box[3], box[4], box[5]]})),
        objectVertices: (ref) => scene.objectVertices(objectKey(ref.model, ref.id)),
        objectTriangles: (ref) => scene.objectTriangles(objectKey(ref.model, ref.id)),
        shiftSource: (sourceName, shift) => scene.shiftSource(sourceName, shift),
    });
}

/** Ask `taker` at each press before whoever had the scene's drags (a selection box's handles, the
 *  section plane's arrow, the selection rectangle) and before the camera. */
export function takePresses(
    scene: Pick<NativeScene, "dragInterceptor">,
    taker: (e: PointerEvent) => ((move: PointerEvent) => void) | null,
): () => void {
    const before = scene.dragInterceptor;
    const intercept = (e: PointerEvent) => taker(e) ?? before?.(e) ?? null;
    scene.dragInterceptor = intercept;
    return () => {
        if (scene.dragInterceptor === intercept) scene.dragInterceptor = before;
    };
}
