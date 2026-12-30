// Measuring what the three.js viewport's frames cost (./viewMeasurer.ts). Loaded when a measurement starts.
import * as THREE from "three";

import {loadedSourceGroups} from "@/state/modelState";
import {isRenderSuspended, requestRender, setRenderSuspended} from "@/state/perfStore";
import {getViewerRuntime} from "@/state/viewerRuntime";
import type {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {DIFF_OVERLAY} from "@/utils/scene/apply_viewer_ops";
import {CLEARED_WITH_MODELS} from "@/utils/scene/clearThreeSceneModels";
import {weldTintShown} from "@/utils/scene/connectionWeldTint";
import {isBatched} from "@/utils/scene/meshLookup";
import {drawSelectionOutline} from "@/utils/scene/selectionOutline";
import {setThreeObjectColors} from "@/utils/scene/threeObjectColors";
import {threeObjectsFaded} from "@/utils/scene/threeObjectFade";
import type {ThreeViewportHandles} from "./threeViewport";
import type {ObjectRef} from "./viewportApi";
import type {ColoredObject, FrameCounts, ViewMeasurer, ViewVariant} from "./viewMeasurer";

/** One step of turning, radians. */
const TURN_STEP = 0.02;

const trianglesOf = (mesh: THREE.Mesh): number => {
    const {index, attributes} = mesh.geometry;
    const ranges = (mesh as Partial<CustomBatchedMesh>).drawRanges;
    let vertices = 0;
    if (ranges instanceof Map && ranges.size) for (const [, count] of ranges.values()) vertices += count;
    else vertices = index?.count ?? attributes.position?.count ?? 0;
    const copies = (mesh as THREE.InstancedMesh).isInstancedMesh ? (mesh as THREE.InstancedMesh).count : 1;
    return (vertices / 3) * copies;
};

function batchedUnder(root: THREE.Object3D): CustomBatchedMesh[] {
    const out: CustomBatchedMesh[] = [];
    root.traverse((o) => void (isBatched(o) && out.push(o)));
    return out;
}

export function createThreeMeasurer({scene, camera, controls}: ThreeViewportHandles): ViewMeasurer {
    const renderer = getViewerRuntime().renderer.current;
    if (!renderer) throw new Error("The view is not up.");
    const gl = renderer.getContext();
    const canvas = renderer.domElement;
    const pixel = new Uint8Array(4);

    const target = "target" in controls ? controls.target.clone() : controls.getTarget(new THREE.Vector3());
    const eye = camera.position.clone();
    const facing = camera.quaternion.clone();
    const spin = () => {
        camera.position.sub(target).applyAxisAngle(camera.up, TURN_STEP).add(target);
        camera.lookAt(target);
        camera.updateMatrixWorld();
    };

    const counted: FrameCounts = {draws: 0, triangles: 0, culling: "none"};
    const draw = renderer.render;
    // The loop's own frames, counted on their way: a picture of the scene to the screen is one, whatever
    // else is drawn with it (the selection's outline, a pick).
    let drawn = 0;
    const countingDraw: typeof renderer.render = function (this: THREE.WebGLRenderer, what, from) {
        draw.call(this, what, from);
        if (what === scene && !renderer.getRenderTarget()) drawn++;
    };
    renderer.render = countingDraw;

    // Left out by layer and not by `visible`, which would take an object's children with it.
    const away = (objects: readonly THREE.Object3D[]) => {
        const masks = objects.map((o) => o.layers.mask);
        objects.forEach((o) => o.layers.disableAll());
        return () => objects.forEach((o, i) => void (o.layers.mask = masks[i]));
    };
    const parts = () => {
        const edges: THREE.Object3D[] = [], faces: THREE.Object3D[] = [], grid: THREE.Object3D[] = [];
        scene.traverse((o) => {
            if (o.type === "GridHelper") grid.push(o);
            else if ((o as THREE.Line).isLine) edges.push(o);
            else if ((o as THREE.Mesh).isMesh) faces.push(o);
        });
        return {edges, faces, grid};
    };

    const suspendedBefore = isRenderSuspended();
    const undos = new Set<() => void>();
    const lost = new Set<() => void>();
    const onContextLost = () => lost.forEach((l) => l());
    canvas.addEventListener("webglcontextlost", onContextLost);

    const measurer: ViewMeasurer = {
        container: canvas.parentElement ?? canvas,
        modelTriangles: () => {
            let n = 0;
            for (const group of getViewerRuntime().modelKeyMap.current?.values() ?? []) {
                group.traverse((o) => {
                    // What is laid over a mesh (its selection, its marks) is no triangle of the model's.
                    if ((o as THREE.Mesh).isMesh && !(isBatched(o.parent) && !isBatched(o))) n += trianglesOf(o as THREE.Mesh);
                });
            }
            return Math.round(n);
        },
        size: () => [gl.drawingBufferWidth, gl.drawingBufferHeight],
        samples: () => {
            const n = Math.max(1, Number(gl.getParameter(gl.SAMPLES)) || 1);
            return {moving: n, resting: n};
        },
        hold: () => setRenderSuspended(true),
        release: () => setRenderSuspended(suspendedBefore),
        frame: () => {
            spin();
            draw.call(renderer, scene, camera);
            // As the loop does (ThreeCanvas.tsx). Its passes count onto the scene's draws; without faces it has none.
            drawSelectionOutline(renderer, scene, camera);
            counted.draws = renderer.info.render.calls;
            counted.triangles = renderer.info.render.triangles;
        },
        counts: () => ({...counted}),
        // Reading a pixel back waits for everything drawn before it.
        cardDone: async () => gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel),
        back: () => {
            camera.position.copy(eye);
            camera.quaternion.copy(facing);
            camera.updateMatrixWorld();
            if ("target" in controls) controls.target.copy(target);
            else void controls.setLookAt(eye.x, eye.y, eye.z, target.x, target.y, target.z, false);
            requestRender();
        },
        variants: ["no-edges", "no-faces", "no-grid", "background", "half-size"],
        apply: (variant: ViewVariant) => {
            const {edges, faces, grid} = parts();
            let put: () => void;
            if (variant === "no-edges") put = away(edges);
            else if (variant === "no-faces") put = away(faces);
            else if (variant === "no-grid") put = away(grid);
            else if (variant === "background") put = away([...edges, ...faces, ...grid]);
            else if (variant === "half-size") {
                const ratio = renderer.getPixelRatio();
                renderer.setPixelRatio(ratio / 2);
                put = () => renderer.setPixelRatio(ratio);
            } else put = () => {};
            const undo = () => void (undos.delete(undo) && put());
            undos.add(undo);
            return undo;
        },
        turn: () => {
            if ("rotate" in controls && !("target" in controls)) void controls.rotate(TURN_STEP, 0, false);
            else spin();
            requestRender();
        },
        zoom: (factor) => {
            if ("target" in controls) camera.position.sub(target).multiplyScalar(factor).add(target);
            else void controls.dollyTo(controls.distance * factor, false);
            requestRender();
        },
        drawn: () => drawn,
        lostBySwitch: () => {
            if (scene.children.some((o) => o.userData?.[CLEARED_WITH_MODELS] || o.name.startsWith(DIFF_OVERLAY))) {
                return "something in the scene was not opened as a model, and can't be handed over to it";
            }
            const groups = [...loadedSourceGroups.values()];
            if (groups.some((g) => !g.visible)) return "a model is hidden as a whole, and would be shown there";
            // A loaded model's group is at the origin: where the model goes is its child's position.
            if (groups.some((g) => g.position.lengthSq() > 0)) return "a model was moved, and would be back in its old place there";
            const looks = new Set(groups.flatMap(batchedUnder).map((mesh) => mesh.temporaryLook));
            if (looks.has("colours") || weldTintShown()) return "objects are coloured by a tool, and would lose those colours there";
            if (looks.has("transparent")) return "the model is shown transparent, and wouldn't be there";
            return looks.has("marks") || threeObjectsFaded() ? "objects are highlighted or faded, and wouldn't be there" : null;
        },
        coloredObjects: () => {
            const out = new Map<string, ColoredObject>();
            for (const [source, group] of loadedSourceGroups.entries()) {
                for (const mesh of batchedUnder(group)) {
                    const {ids} = mesh.getSortedSegments();
                    mesh.userColorSnapshot()?.forEach((packed, i) => {
                        if (packed) out.set(`${source}\n${ids[i]}`, {source, id: ids[i], color: `#${(packed & 0xffffff).toString(16).padStart(6, "0")}`});
                    });
                }
            }
            return [...out.values()];
        },
        colorObjects: (objects) => {
            const refs = new Map<string, ObjectRef[]>();
            const wanted = new Map<string, Map<string, string>>();
            for (const {source, id, color} of objects) {
                if (!wanted.has(source)) wanted.set(source, new Map());
                wanted.get(source)!.set(id, color);
            }
            const names = new Map<THREE.Object3D, string>();
            for (const [key, group] of getViewerRuntime().modelKeyMap.current ?? []) names.set(group, key);
            for (const [source, colors] of wanted) {
                const group = loadedSourceGroups.get(source);
                for (const mesh of group ? batchedUnder(group) : []) {
                    let model: string | undefined;
                    for (let o: THREE.Object3D | null = mesh; o && !model; o = o.parent) model = names.get(o);
                    if (!model) continue;
                    for (const id of mesh.drawRanges.keys()) {
                        const color = colors.get(id);
                        if (!color) continue;
                        if (!refs.has(color)) refs.set(color, []);
                        refs.get(color)!.push({model, id, node: mesh.name});
                    }
                }
            }
            for (const [color, of] of refs) setThreeObjectColors(of, color);
        },
        onLost: (listener) => {
            lost.add(listener);
            return () => void lost.delete(listener);
        },
        dispose: () => {
            for (const undo of [...undos]) undo();
            if (renderer.render === countingDraw) renderer.render = draw;
            canvas.removeEventListener("webglcontextlost", onContextLost);
            lost.clear();
            measurer.release();
            measurer.back();
        },
    };
    return measurer;
}
