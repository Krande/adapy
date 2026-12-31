// One small model on both viewports: the same objects, in the same file coordinates, as the three.js
// viewport holds them (draw ranges of a batched mesh under the loader's two groups) and as the
// three.js-free one does (a stand-in renderer, the triangles read from the bytes of a real GLB).
// Import after the browser globals a test needs.
import * as THREE from "three";

import {loadedSourceGroups} from "@/state/modelState";
import {setSceneOffset} from "@/state/sceneFrameStore";
import {CustomBatchedMesh} from "@/utils/mesh_select/CustomBatchedMesh";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {registerNodeAnimation} from "@/utils/scene/animations/nodeAnimation";
import {addThreeModelBox} from "@/utils/scene/threeModelBox";
import type {ViewportApi} from "@/viewport/api/viewportApi";
import type {NativeScene as Scene} from "@/viewport/native/nativeScene";

const g = globalThis as unknown as Record<string, unknown>;
g.ResizeObserver ??= class {
    observe() {}
    disconnect() {}
};
g.requestAnimationFrame ??= () => 1;
g.cancelAnimationFrame ??= () => {};

const {createThreeViewport} = await import("@/viewport/api/threeViewport");
const {NativeScene} = await import("@/viewport/native/nativeScene");
const {createNativeViewportApi} = await import("@/viewport/native/nativeViewportApi");

export type V3 = [number, number, number];

export interface MeshObject {
    id: string;
    /** "" for one the file gives no name. */
    name: string;
    /** xyz per vertex, in the model's own coordinates. */
    positions: number[];
    indices: number[];
}

const FACES = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]];

/** A box, each face with corners of its own, as a mesher makes it. */
export function boxObject(id: string, name: string, min: V3, max: V3): MeshObject {
    const positions: number[] = [], indices: number[] = [];
    for (const face of FACES) {
        const at = positions.length / 3;
        for (const c of face) positions.push(c & 1 ? max[0] : min[0], c & 2 ? max[1] : min[1], c & 4 ? max[2] : min[2]);
        indices.push(at, at + 1, at + 2, at, at + 2, at + 3);
    }
    return {id, name, positions, indices};
}

interface Merged {
    /** The node's own translation: the positions are 32-bit, and small only from there. */
    node: V3;
    positions: Float32Array;
    indices: Uint32Array;
    ranges: Record<string, [number, number]>;
    hierarchy: Record<string, [string, string]>;
}

function merged(objects: readonly MeshObject[], node: V3): Merged {
    const positions: number[] = [], indices: number[] = [];
    const ranges: Merged["ranges"] = {}, hierarchy: Merged["hierarchy"] = {};
    for (const o of objects) {
        const at = positions.length / 3;
        ranges[o.id] = [indices.length, o.indices.length];
        if (o.name) hierarchy[o.id] = [o.name, "*"];
        o.positions.forEach((v, i) => positions.push(v - node[i % 3]));
        for (const i of o.indices) indices.push(i + at);
    }
    return {node, positions: Float32Array.from(positions), indices: Uint32Array.from(indices), ranges, hierarchy};
}

export interface ShowOptions {
    /** The nodes have an animation: at its end (1 s) everything is drawn 100 higher. */
    moves?: boolean;
    /** Every object is drawn again, by a node of its own, this far from the first one. */
    again?: V3;
}

/** The translations of the nodes that draw the model's mesh. */
const nodesOf = (m: Merged, {again}: ShowOptions): V3[] => (again ? [m.node, [m.node[0] + again[0], m.node[1] + again[1], m.node[2] + again[2]]] : [m.node]);

function glbOf(m: Merged, options: ShowOptions): Uint8Array {
    const nodes = nodesOf(m, options);
    const bin = new Uint8Array(m.positions.byteLength + m.indices.byteLength);
    bin.set(new Uint8Array(m.positions.buffer), 0);
    bin.set(new Uint8Array(m.indices.buffer), m.positions.byteLength);
    let text = JSON.stringify({
        asset: {version: "2.0"},
        scene: 0,
        scenes: [{nodes: nodes.map((_, i) => i), extras: {...Object.fromEntries(nodes.map((_, i) => [`draw_ranges_node${i}`, m.ranges])), id_hierarchy: m.hierarchy}}],
        nodes: nodes.map((translation, i) => ({name: `node${i}`, mesh: 0, translation})),
        meshes: [{primitives: [{attributes: {POSITION: 0}, indices: 1, mode: 4}]}],
        accessors: [
            {bufferView: 0, componentType: 5126, count: m.positions.length / 3, type: "VEC3"},
            {bufferView: 1, componentType: 5125, count: m.indices.length, type: "SCALAR"},
        ],
        bufferViews: [
            {buffer: 0, byteOffset: 0, byteLength: m.positions.byteLength},
            {buffer: 0, byteOffset: m.positions.byteLength, byteLength: m.indices.byteLength},
        ],
        buffers: [{byteLength: bin.length}],
    });
    while (text.length % 4) text += " ";
    const json = new TextEncoder().encode(text);
    const out = new Uint8Array(28 + json.length + bin.length);
    const view = new DataView(out.buffer);
    [0x46546c67, 2, out.length, json.length, 0x4e4f534a].forEach((v, i) => view.setUint32(i * 4, v, true));
    out.set(json, 20);
    view.setUint32(20 + json.length, bin.length, true);
    view.setUint32(24 + json.length, 0x004e4942, true);
    out.set(bin, 28 + json.length);
    return out;
}

export interface ShownModel {
    viewport: ViewportApi;
    /** The key both viewports know the model by. */
    model: string;
    /** Draw the model beside its place, as the side-by-side view does; [0, 0, 0] puts it back. */
    shift(by: V3): void;
}

export const MODEL_KEY = "model-key";

/** The model loaded as `sourceName` on the viewport of `kind`, at `offset` from its own coordinates. */
export function showModel(kind: "three" | "native", sourceName: string, objects: readonly MeshObject[], offset: V3, node: V3 = [0, 0, 0], options: ShowOptions = {}): ShownModel {
    setSceneOffset(offset);
    return kind === "three" ? showThree(sourceName, merged(objects, node), offset, options) : showNative(sourceName, objects, merged(objects, node), offset, options);
}

function showThree(sourceName: string, m: Merged, offset: V3, options: ShowOptions): ShownModel {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(m.positions, 3));
    geometry.setIndex(new THREE.BufferAttribute(m.indices, 1));
    const gltfScene = new THREE.Group();
    gltfScene.userData = {__sourceSpaceRoot: true, id_hierarchy: m.hierarchy};
    gltfScene.position.set(...offset);
    const nodes = nodesOf(m, options);
    nodes.forEach((at, i) => {
        const mesh = new CustomBatchedMesh(geometry, new THREE.MeshBasicMaterial(), new Map(Object.entries(m.ranges)), MODEL_KEY, true, null);
        mesh.name = `node${i}`;
        mesh.position.set(...at);
        gltfScene.add(mesh);
    });
    const group = new THREE.Group();
    group.add(gltfScene);
    const scene = new THREE.Scene();
    scene.add(group);
    loadedSourceGroups.set(sourceName, group);
    getViewerRuntime().scene.current = scene;
    scene.updateMatrixWorld(true);
    addThreeModelBox(group);
    if (options.moves) {
        const tracks = nodes.map((at, i) => new THREE.VectorKeyframeTrack(`node${i}.position`, [0, 1], [...at, at[0], at[1], at[2] + 100]));
        registerNodeAnimation(gltfScene, [new THREE.AnimationClip("up", 1, tracks)]);
    }
    const viewport = createThreeViewport({scene, camera: new THREE.PerspectiveCamera(), controls: {} as never});
    return {viewport, model: MODEL_KEY, shift: (by) => void group.position.set(...by)};
}

function showNative(sourceName: string, objects: readonly MeshObject[], m: Merged, offset: V3, options: ShowOptions): ShownModel {
    loadedSourceGroups.delete(sourceName);
    const heap = new ArrayBuffer(1 << 20);
    const module = {_malloc: () => 1024, _free: () => {}, HEAPU8: new Uint8Array(heap), HEAPU32: new Uint32Array(heap), HEAPF32: new Float32Array(heap)};
    const boxOf = (o: MeshObject): number[] => {
        const b = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
        o.positions.forEach((v, i) => {
            for (const by of [0, options.again?.[i % 3] ?? 0]) {
                const at = v + by + offset[i % 3];
                b[i % 3] = Math.min(b[i % 3], at);
                b[(i % 3) + 3] = Math.max(b[(i % 3) + 3], at);
            }
        });
        return b;
    };
    // The file's tree: a level above the objects that draws nothing, then the objects.
    const n = objects.length;
    const own = {
        loadGlb: () => ({
            bounds: [0, 0, 0, 1, 1, 1], extras: "", adaExtData: "", featureEdges: 0, nodeObjects: false,
            ...(options.moves ? {animationSet: 0, animations: [{name: "up", duration: 1}], animatedNodes: Int32Array.from([0])} : {}),
            geometries: [{geometry: 1, instance: 1, topology: 0, vertexCount: 3, vertexColors: false, featureEdges: false, segmentObjects: Int32Array.from(objects, (_, i) => i + 1), node: 0}],
            objects: {
                count: n + 1, ids: ["level", ...objects.map((o) => o.id)], names: ["level", ...objects.map((o) => o.name)],
                parents: Int32Array.from([-1, ...objects.map(() => 0)]), bounds: Float32Array.from([...boxOf(objects[0]), ...objects.flatMap(boxOf)]),
                triangles: new Uint32Array(n + 1), segmentOffsets: Uint32Array.from([0, ...objects.map((_, i) => i), n]),
                segments: Uint32Array.from(objects.flatMap((_, i) => [1, i])),
            },
        }),
        cameraPose: () => ({eye: [-5, 5, 5], target: [0, 0, 0], up: [0, 0, 1], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1}),
        cameraUpdate: () => false,
        instanceMatrix: () => Float32Array.from([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
    };
    const renderer = new Proxy(own, {get: (target, name) => (target as Record<string | symbol, unknown>)[name] ?? (() => undefined)});
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const canvas = {width: 800, height: 600, remove: () => {}, after: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: new Promise(() => {}), destroy: () => {}};
    const Ctor = NativeScene as unknown as new (...args: unknown[]) => Scene;
    const scene = new Ctor({clientWidth: 800, clientHeight: 600}, input, canvas, module, renderer, device);
    scene.load(glbOf(m, options), MODEL_KEY, {sourceName});
    setSceneOffset(offset); // the scene is placed by it
    const viewport = createNativeViewportApi(scene);
    return {viewport, model: MODEL_KEY, shift: (by) => void viewport.shiftSource!(sourceName, by)};
}
