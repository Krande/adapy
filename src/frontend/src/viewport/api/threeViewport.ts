// The three.js viewport behind the viewport interface: each call is what the command or key did before the
// interface existed, moved here unchanged. The modules are imported on first use, as the commands
// imported them, so the boot path does not pay for the scene helpers.
import type * as THREE from "three";
import {Box3, Vector3} from "three";
import type CameraControls from "camera-controls";
import type {OrbitControls} from "three/examples/jsm/controls/OrbitControls";

import {type CameraView} from "@/layout/coreCommandIds";
import {loadedSourceGroups, useModelState} from "@/state/modelState";
import {useObjectInfoStore} from "@/state/objectInfoStore";
import {sceneOffset} from "@/state/sceneFrameStore";
import {requestRender} from "@/state/perfStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useTreeViewStore} from "@/state/treeViewStore";
import {getViewerRuntime} from "@/state/viewerRuntime";
import type {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {batchedMeshOf, isBatched, sourceSpaceRoot} from "@/utils/scene/meshLookup";
import {matrixProjector} from "@/utils/scene/fea/labelPlacement";
import {createThreeResultMesh} from "@/utils/scene/fea/threeResultLayer";
import {recordViewerAction} from "@/utils/scene/viewerHistory";
import {captureThreeState, restoreThreeState, threeStateChange} from "@/utils/scene/threeViewportState";
import {captureThreeObjectColors, restoreThreeObjectColors, setThreeObjectColors, setThreeObjectMarks, threeObjectColorCount} from "@/utils/scene/threeObjectColors";
import {setThreeObjectFade, setThreeTransparentView} from "@/utils/scene/threeObjectFade";
import {recordObjectColors} from "./objectColors";
import {RangeSet, rangesInCameraRect, rangesInWorldBox, threeSelectionBounds} from "@/utils/bboxSelection/threeBoxSelection";
import {rangesCentroidWorld} from "@/utils/viewer/pipeTrace";
import type {BillboardLayer} from "./billboards";
import {createThreeBillboardLayer} from "./threeBillboards";
import type {OverlayLayer} from "./overlayLayer";
import {createThreeOverlayLayer} from "./threeOverlays";
import type {ImageLayer} from "./imageLayer";
import {createThreeImageLayer} from "./threeImages";
import {beginThreeFrameCapture} from "./threeFrameCapture";
import {sceneNodeAnimation} from "@/utils/scene/animations/nodeAnimation";
import {threeModelNodes} from "./threeModelPose";
import {threeSourceObjects} from "./threeSourceObjects";
import {frameBox} from "@/components/viewer/sceneHelpers/cameraFit";
import {rangeBounds} from "@/utils/bboxSelection/rangeBounds";
import {ancestorChain, buildTreeIndices, type TreeIndices} from "@/utils/tree_view/treeGraph";
import type {TreeNodeData} from "@/components/tree_view/CustomNode";
import {modelBox, type ModelBounds, type ObjectRef, type ObjectVisibilityReader, type SelectedObjectBox, type SetSelectionOptions, type ViewportApi} from "./viewportApi";

/** The GLB node that draws `ref`: the caller's, or the Scene tree row's. */
const nodeOf = (ref: ObjectRef): string | null | undefined =>
    ref.node !== undefined ? ref.node : useTreeViewStore.getState().findNodeByRangeId(ref.model, ref.id)?.node_name;

/** `refs` as draw ranges, grouped by the mesh that draws them. */
function rangesOf(refs: Iterable<ObjectRef>): Map<CustomBatchedMesh, Set<string>> {
    const out = new Map<CustomBatchedMesh, Set<string>>();
    const cache = new Map<string, CustomBatchedMesh>();
    for (const ref of refs) {
        const node = nodeOf(ref);
        const mesh = node ? batchedMeshOf(ref.model, node, cache) : null;
        if (!mesh) continue;
        const ids = out.get(mesh) ?? new Set<string>();
        ids.add(ref.id);
        out.set(mesh, ids);
    }
    return out;
}

function threeVisibilityReader(): ObjectVisibilityReader {
    const cache = new Map<string, CustomBatchedMesh>();
    return (model, id, node) => {
        const name = node !== undefined ? node : useTreeViewStore.getState().findNodeByRangeId(model, id)?.node_name;
        const mesh = name ? batchedMeshOf(model, name, cache) : null;
        if (!mesh) return null;
        return mesh.getHiddenRanges().has(id) ? "hidden" : "shown";
    };
}

/** The key a mesh's ranges are known by outside the scene (a tree row's `model_key`). */
function modelKeyOf(mesh: unknown): string | undefined {
    const m = mesh as {unique_key?: string; userData?: Record<string, unknown>};
    return m.unique_key ?? (m.userData ? (m.userData["unique_hash"] as string | undefined) : undefined);
}

/** The three.js selection (meshes and their draw ranges) as object refs. */
export function threeSelectionRefs(): ObjectRef[] {
    const out: ObjectRef[] = [];
    for (const [mesh, ranges] of useSelectedObjectStore.getState().selectedObjects) {
        const model = modelKeyOf(mesh);
        if (!model) continue;
        for (const id of ranges) out.push({model, id});
    }
    return out;
}

/** The Scene tree's parent index, per tree: made the first time it is asked after the tree changed. */
const treeIndices = new WeakMap<TreeNodeData, TreeIndices>();

/** An object's name as its Scene tree row has it, and the rows above it from the model's root row
 *  down (the container of the loaded models left out). */
function treeNamePath(model: string, id: string): {name: string | null; path: string[]} {
    const tree = useTreeViewStore.getState();
    const node = tree.findNodeByRangeId(model, id);
    if (!node || !tree.treeData) return {name: node?.name || null, path: []};
    let idx = treeIndices.get(tree.treeData);
    if (!idx) treeIndices.set(tree.treeData, (idx = buildTreeIndices(tree.treeData)));
    const above = ancestorChain(node, idx).slice(1).filter((n) => n.id !== "__roots__");
    return {name: node.name || null, path: above.reverse().map((n) => n.name)};
}

/** The three.js selection, a box per draw range in the model's own coordinates: the range's world
 *  box less the scene frame's offset (state/sceneFrameStore). */
export function threeSelectionBoxes(): SelectedObjectBox[] {
    const out: SelectedObjectBox[] = [];
    const offset = sceneOffset();
    for (const [mesh, ids] of useSelectedObjectStore.getState().selectedObjects) {
        const model = isBatched(mesh) && ids.size ? modelKeyOf(mesh) : undefined;
        const rb = model ? rangeBounds(mesh as CustomBatchedMesh) : null;
        if (!model || !rb) continue;
        for (let r = 0; r < rb.ids.length; r++) {
            const id = rb.ids[r], o = r * 6;
            if (!ids.has(id) || !Number.isFinite(rb.bounds[o])) continue;
            out.push({model, id, ...treeNamePath(model, id), ...modelBox(rb.bounds.subarray(o, o + 3), rb.bounds.subarray(o + 3, o + 6), offset)});
        }
    }
    return out;
}

/** Select `refs` in the three.js scene: each one's mesh is the one its GLB node names. One undo step.
 *  Returns how many draw ranges it selected. */
export function setThreeSelection(refs: Iterable<ObjectRef>, options: SetSelectionOptions = {}): number {
    const store = useSelectedObjectStore.getState();
    // What this viewport found itself (the ranges a box or a rectangle takes) comes grouped by mesh:
    // there is nothing to look up, and no pair is made per range.
    if (refs instanceof RangeSet) {
        recordViewerAction("select", () => {
            if (!options.add) store.clearSelectedObjects();
            if (refs.size) store.addRangesByMesh(refs.groups);
            options.within?.();
        }, {coalesce: options.coalesce});
        requestRender();
        return refs.size;
    }
    const models = getViewerRuntime().modelKeyMap.current;
    const tree = useTreeViewStore.getState();
    const batch: [THREE.Object3D, string][] = [];
    // A mesh is looked up by name once per call, not once per object: a subtree of thousands of
    // objects usually draws from a handful of meshes, and getObjectByName walks the model.
    const meshes = new Map<string, THREE.Object3D | null>();
    // Consecutive objects are nearly always drawn by the same mesh: the last answer is tried first,
    // so a run of them costs two comparisons each and no key is built.
    let lastModel: string | null = null;
    let lastNode: string | null = null;
    let lastMesh: THREE.Object3D | null = null;
    let asked = 0;
    for (const ref of refs) {
        asked++;
        const meshName = ref.node !== undefined ? ref.node : tree.findNodeByRangeId(ref.model, ref.id)?.node_name;
        if (!meshName) continue;
        if (ref.model !== lastModel || meshName !== lastNode) {
            const key = `${ref.model}\n${meshName}`;
            let mesh = meshes.get(key);
            if (mesh === undefined) meshes.set(key, (mesh = models?.get(ref.model)?.getObjectByName(meshName) ?? null));
            lastModel = ref.model;
            lastNode = meshName;
            lastMesh = mesh;
        }
        if (lastMesh) batch.push([lastMesh, ref.id]);
    }
    const record = {coalesce: options.coalesce};
    if (options.add) {
        if (batch.length || options.within) {
            recordViewerAction("select", () => {
                if (batch.length) store.addBatchofMeshes(batch);
                options.within?.();
            }, record);
        }
    } else if (!asked) {
        recordViewerAction("clear-selection", () => {
            store.clearSelectedObjects();
            options.within?.();
        }, record);
    } else {
        recordViewerAction("select", () => {
            store.clearSelectedObjects();
            if (batch.length) store.addBatchofMeshes(batch);
            options.within?.();
        }, record);
    }
    requestRender();
    return batch.length;
}

let boundsOf: THREE.Box3 | null = null;
let bounds: ModelBounds | null = null;

/** The models' box in the store as numbers: the same array until its numbers change. */
function threeModelBounds(): ModelBounds | null {
    const box = useModelState.getState().boundingBox;
    if (box === boundsOf) return bounds;
    boundsOf = box;
    const now: ModelBounds | null = box && !box.isEmpty() ? [box.min.x, box.min.y, box.min.z, box.max.x, box.max.y, box.max.z] : null;
    if (!now || !bounds || now.some((v, i) => v !== bounds![i])) bounds = now;
    return bounds;
}

const visibility = () => import("@/utils/scene/visibility");
const cameraHandlers = () => import("@/components/viewer/sceneHelpers/setupCameraControlsHandlers");
const cameraKeys = () => import("@/components/viewer/sceneHelpers/cameraKeys");
const measuring = () => import("@/utils/measure/threeMeasure");
let threeMeasure: Awaited<ReturnType<typeof measuring>> | null = null;

export interface ThreeViewportHandles {
    scene: THREE.Scene;
    camera: THREE.PerspectiveCamera;
    controls: CameraControls | OrbitControls;
}

/** The viewport interface over the three.js scene, camera and controls of one mounted canvas. */
export function createThreeViewport(h: ThreeViewportHandles): ViewportApi {
    const layers = new Map<string, BillboardLayer>();
    const overlayLayers = new Map<string, OverlayLayer>();
    const imageLayers = new Map<string, ImageLayer>();
    return {
        kind: "three",
        unavailable: () => null,
        selectionCount: () => {
            let n = 0;
            for (const ids of useSelectedObjectStore.getState().selectedObjects.values()) n += ids.size;
            return n;
        },
        selection: threeSelectionRefs,
        selectionToken: () => useSelectedObjectStore.getState().selectedObjects,
        onSelectionChange: (listener) =>
            useSelectedObjectStore.subscribe((s, prev) => void (s.selectedObjects !== prev.selectedObjects && listener())),
        setSelection: setThreeSelection,
        // What clicking empty space in the tree does: one undo entry, the info panel emptied.
        clearSelection: () =>
            void import("@/utils/scene/viewerHistory").then((m) => {
                m.recordViewerAction("clear-selection", () => useSelectedObjectStore.getState().clearSelectedObjects());
                useObjectInfoStore.getState().setName(null);
                useObjectInfoStore.getState().setSelectedNodeId(null);
                requestRender();
            }),
        // Each of these is one undo / redo entry, however many objects it covers.
        hide: (refs) => {
            recordViewerAction("hide", () => {
                for (const [mesh, ids] of rangesOf(refs)) mesh.hideBatchDrawRange(ids);
                // As Shift+H: the selection overlay would keep drawing what was just hidden.
                useSelectedObjectStore.getState().clearSelectedObjects();
            });
            requestRender();
        },
        show: (refs) => {
            recordViewerAction("show", () => {
                for (const [mesh, ids] of rangesOf(refs)) mesh.unhideBatchDrawRange(ids);
            });
            requestRender();
        },
        isolate: (refs) => {
            const scene = getViewerRuntime().scene.current ?? h.scene;
            if (!scene) return;
            const keep = rangesOf(refs);
            recordViewerAction("isolate", () => {
                scene.traverse((obj) => {
                    if (isBatched(obj)) obj.isolateDrawRanges(keep.get(obj) ?? new Set());
                });
            });
            requestRender();
        },
        objectVisibility: threeVisibilityReader,
        // A colour per draw range, through each mesh's colour attribute: one undo entry per call.
        setObjectColors: (refs, color) => recordObjectColors(color === null, () => setThreeObjectColors(refs, color)),
        objectColorCount: threeObjectColorCount,
        captureObjectColors: captureThreeObjectColors,
        restoreObjectColors: restoreThreeObjectColors,
        // Marks: an overlay per mesh over the selection's, no undo entry.
        setObjectMarks: setThreeObjectMarks,
        // Fading: the meshes' hidden slot drawn as a ghost (utils/scene/threeObjectFade.ts).
        setObjectFade: setThreeObjectFade,
        // Transparent view: each object in its own colour at custom opacity (utils/scene/threeObjectFade.ts).
        setTransparentView: setThreeTransparentView,
        // Undo: the hidden ranges per mesh and the selection store, as the history noted them itself
        // before it asked the viewport (utils/scene/threeViewportState.ts).
        captureState: captureThreeState,
        stateChange: threeStateChange,
        restoreState: restoreThreeState,
        // Where the loader put the model's own frame: its source-space root, recentred with the scene.
        sourceOrigin: (sourceName) => {
            const group = loadedSourceGroups.get(sourceName);
            if (!group) return null;
            const root = sourceSpaceRoot(group);
            root.updateWorldMatrix(true, false);
            const p = root.getWorldPosition(new Vector3());
            return [p.x, p.y, p.z];
        },
        unloadSource: () => false,
        // Loaded on use: the teardown frees GPU buffers through the mesh picker, whose worker this
        // module must not pull in at import.
        clearModels: () => void import("@/utils/scene/clearThreeSceneModels").then((m) => m.clearThreeSceneModels()),
        saveScreenshot: (fileName) => void import("@/utils/takeScreenshot").then((m) => m.takeScreenshot(fileName)),
        // An export's frames, rendered with a copy of the camera at the export's size (./threeFrameCapture.ts).
        beginFrameCapture: beginThreeFrameCapture,
        measurer: () => import("./threeMeasurer").then((m) => m.createThreeMeasurer(h)),
        modelBounds: threeModelBounds,
        onModelBoundsChange: (listener) => {
            let before = threeModelBounds();
            return useModelState.subscribe((s, prev) => {
                if (s.boundingBox === prev.boundingBox) return;
                const now = threeModelBounds();
                if (now === before) return;
                before = now;
                listener();
            });
        },
        // A result mesh from typed arrays, added to the scene. The streaming loader's own result
        // mesh comes in as a GLB (with its selection and overlays) and is wrapped by the same layer
        // (threeResultLayer); replacing the model is that loader's job here, so `replaceModel` only
        // frames the new mesh.
        results: {
            createResultMesh: (data, opts) => {
                const layer = createThreeResultMesh(data, getViewerRuntime().scene.current ?? h.scene);
                if (opts?.replaceModel) {
                    void cameraHandlers().then((m) => {
                        m.fitAllView(h.scene, h.camera, h.controls);
                        requestRender();
                    });
                }
                requestRender();
                return layer;
            },
        },
        hideSelected: () => void visibility().then((m) => m.hideSelectedRanges()),
        hideOthers: () => void visibility().then((m) => m.hideUnselectedRanges()),
        showAll: () => void visibility().then((m) => m.unhideAllRanges()),
        showComplement: () => void visibility().then((m) => m.showComplementRanges()),
        // Read-only and asked for on every menu/palette render (the "Nothing is hidden" disabled
        // reason), so this does NOT go through the lazily-loaded `visibility` module (unlike the
        // actions above): `isBatched` is already an eager import here for the same reason.
        hasHidden: () => {
            const scene = getViewerRuntime().scene.current;
            if (!scene) return false;
            let found = false;
            scene.traverse((obj) => {
                if (!found && isBatched(obj) && obj.getHiddenRanges().size > 0) found = true;
            });
            return found;
        },
        // Each object once: by the model it is in and its draw range, however many meshes draw it
        // (a model's solids and its lines). No Scene tree needed: a model opened from disk has none.
        hiddenCount: () => {
            const scene = getViewerRuntime().scene.current;
            if (!scene) return 0;
            const hidden = new Set<string>();
            scene.traverse((obj) => {
                if (!isBatched(obj)) return;
                const ranges = obj.getHiddenRanges();
                if (!ranges.size) return;
                const model = modelKeyOf(obj) ?? obj.uuid;
                for (const id of ranges) hidden.add(`${model}\u0000${id}`);
            });
            return hidden.size;
        },
        fitAll: () =>
            void cameraHandlers().then((m) => {
                m.fitAllView(h.scene, h.camera, h.controls);
                requestRender();
            }),
        fitSelection: () =>
            void cameraHandlers().then((m) => {
                m.fitSelectionView(h.camera, h.controls);
                requestRender();
            }),
        setView: (view: CameraView) =>
            void import("@/components/viewer/sceneHelpers/namedViews").then((m) => {
                m.applyNamedView(view, h.scene, h.camera, h.controls, useModelState.getState().zIsUp);
                requestRender();
            }),
        resetCamera: () => void cameraHandlers().then((m) => m.resetCameraHome(h.camera, h.controls)),
        cameraPose: () => {
            const position = h.camera.position;
            const target = "target" in h.controls ? h.controls.target : h.controls.getTarget(new Vector3());
            const up = h.camera.up;
            return {eye: [position.x, position.y, position.z], target: [target.x, target.y, target.z], up: [up.x, up.y, up.z], fovDeg: h.camera.fov};
        },
        // The three.js viewport's own input drives its controls directly; this is for a caller that
        // only has a pose. Roll is the 3D mouse's, which keeps it itself on this viewport.
        setCameraPose: (eye, target) => {
            if ("target" in h.controls) {
                h.camera.position.set(eye[0], eye[1], eye[2]);
                h.controls.target.set(target[0], target[1], target[2]);
                h.controls.update();
            } else {
                void h.controls.setLookAt(eye[0], eye[1], eye[2], target[0], target[1], target[2], false);
            }
            requestRender();
        },
        setCameraFov: (fovDeg) => {
            const camera = getViewerRuntime().camera.current ?? h.camera;
            if (!(fovDeg > 0) || Math.abs(camera.fov - fovDeg) < 1e-6) return;
            camera.fov = fovDeg;
            camera.updateProjectionMatrix();
            requestRender();
        },
        orbitStep: (right, up) =>
            void cameraKeys().then((m) => {
                m.orbitByStep(h.controls, h.camera, right, up);
                requestRender();
            }),
        panStep: (right, up) =>
            void cameraKeys().then((m) => {
                m.panByStep(h.controls, h.camera, right, up);
                requestRender();
            }),
        objectsCentre: (refs) => {
            const c = rangesCentroidWorld(refs.map((ref) => [ref.model, ref.id] as const));
            return c ? [c.x, c.y, c.z] : null;
        },
        billboards: (name) => {
            let layer = layers.get(name);
            if (!layer) {
                const made = createThreeBillboardLayer(h.scene, name);
                layer = {...made, dispose: () => (layers.delete(name), made.dispose())};
                layers.set(name, layer);
            }
            return layer;
        },
        // Lines and points over the model, in the scene on screen.
        overlays: (name) => {
            let layer = overlayLayers.get(name);
            if (!layer) {
                const made = createThreeOverlayLayer(() => getViewerRuntime().scene.current ?? h.scene ?? null, name);
                layer = {...made, dispose: () => (overlayLayers.delete(name), made.dispose())};
                overlayLayers.set(name, layer);
            }
            return layer;
        },
        // Images lying in the world, in the scene on screen.
        images: (name) => {
            let layer = imageLayers.get(name);
            if (!layer) {
                const made = createThreeImageLayer(() => getViewerRuntime().scene.current ?? h.scene ?? null, name);
                layer = {...made, dispose: () => (imageLayers.delete(name), made.dispose())};
                imageLayers.set(name, layer);
            }
            return layer;
        },
        // The moving parts of the loaded GLBs, each on a mixer of its own (nodeAnimation.ts).
        modelAnimation: sceneNodeAnimation,
        // A node is an object of the loaded scene (./threeModelPose.ts).
        modelNodes: threeModelNodes,
        setOrbitPivot: (point) =>
            void import("@/components/viewer/sceneHelpers/setupPointerHandler").then((m) => {
                m.applyOrbitPoint(getViewerRuntime().controls.current ?? h.controls, new Vector3(point[0], point[1], point[2]));
                requestRender();
            }),
        fitBox: (min, max) => {
            const rt = getViewerRuntime();
            const camera = rt.camera.current ?? h.camera;
            const controls = rt.controls.current ?? h.controls;
            const box = new Box3(new Vector3(min[0], min[1], min[2]), new Vector3(max[0], max[1], max[2]));
            if (box.isEmpty() || !camera || !controls) return false;
            frameBox(box, camera, controls);
            rt.updateLight.current?.();
            requestRender();
            return true;
        },
        // Box selection: decided on the triangles and the cached range bounds, as before the interface.
        objectsInBox: rangesInWorldBox,
        objectsInScreenRect: (rect, mode) => rangesInCameraRect(rect, mode, h.camera),
        selectionBounds: threeSelectionBounds,
        selectionBoxes: threeSelectionBoxes,
        projectToScreen: (world, count, out) => {
            const rt = getViewerRuntime();
            const camera = rt.camera.current ?? h.camera;
            const el = rt.renderer.current?.domElement;
            const width = el?.clientWidth ?? 0, height = el?.clientHeight ?? 0;
            return matrixProjector(camera.matrixWorldInverse.elements, camera.projectionMatrix.elements, width, height, -1)(world, count, out);
        },
        onCameraChange: (listener) => {
            // The camera is moved by the controls, by commands and by animations, none of which
            // says so in one place: its matrices and the view's size are compared once a frame
            // for as long as someone listens. Numbers only, nothing allocated.
            const seen = new Float64Array(34);
            let raf = 0;
            const check = () => {
                raf = requestAnimationFrame(check);
                const rt = getViewerRuntime();
                const camera = rt.camera.current ?? h.camera;
                const el = rt.renderer.current?.domElement;
                const world = camera.matrixWorld.elements, proj = camera.projectionMatrix.elements;
                let changed = false;
                for (let i = 0; i < 34; i++) {
                    const v = i < 16 ? world[i] : i < 32 ? proj[i - 16] : i === 32 ? (el?.clientWidth ?? 0) : (el?.clientHeight ?? 0);
                    if (seen[i] !== v) {
                        seen[i] = v;
                        changed = true;
                    }
                }
                if (changed) listener();
            };
            raf = requestAnimationFrame(check);
            return () => cancelAnimationFrame(raf);
        },
        // Measuring: the GPU pick refined on the picked object's triangles, and an object's feature
        // edges from its draw range (utils/measure/threeMeasure.ts). Loaded with the first point asked
        // for; an object's edges are only asked for once a point found it.
        surfaceAt: (x, y) =>
            measuring().then((m) => {
                threeMeasure = m;
                return m.threeSurfaceAt(x, y);
            }),
        sourceObjects: threeSourceObjects,
        featureEdges: (ref) => threeMeasure?.threeFeatureEdges(ref) ?? null,
    };
}
