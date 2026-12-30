// The selection outline on the three.js-free viewport, of what moves on its own: a result's elements (drawn at
// base + influence * displacement) and the nodes an animation places. The real scene and the real outline over a
// stand-in renderer and GPU device; what is compared is the vertices of the outline drawn in a frame.
import assert from "node:assert/strict";
import {test} from "node:test";

import {BufferUsage} from "@/viewport/adacpp/gpuTypes";

const storage = {getItem: () => null, setItem: () => {}, removeItem: () => {}};
const globals = globalThis as unknown as Record<string, unknown>;
globals.sessionStorage = storage;
globals.localStorage = storage;
globals.ResizeObserver = class {
    observe() {}
    disconnect() {}
};
globals.requestAnimationFrame = () => 1;
globals.cancelAnimationFrame = () => {};
Object.defineProperty(globalThis, "navigator", {configurable: true, value: {gpu: {getPreferredCanvasFormat: () => "bgra8unorm"}}});
globals.document = {
    createElement: () => ({
        style: {}, width: 0, height: 0, remove: () => {},
        getContext: () => ({configure: () => {}, unconfigure: () => {}, getCurrentTexture: () => ({createView: () => ({}), destroy: () => {}})}),
    }),
};

const {NativeScene, objectKey} = await import("@/viewport/native/nativeScene");
const {MAX_FOLLOWED_VERTICES} = await import("@/viewport/native/movingOutline");
type Scene = import("@/viewport/native/nativeScene").NativeScene;

const EYE = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
/** The one triangle of the object "tri". */
const TRIANGLE = [0, 0, 0, 1, 0, 0, 0, 1, 0];
const by = (dx: number, dy = 0, dz = 0) => TRIANGLE.map((v, i) => v + [dx, dy, dz][i % 3]);

/** A GLB of one object, "tri": that triangle. */
function triangleGlb(): Uint8Array {
    const bin = new Uint8Array(48);
    bin.set(new Uint8Array(new Float32Array(TRIANGLE).buffer), 0);
    bin.set(new Uint8Array(new Uint32Array([0, 1, 2]).buffer), 36);
    let text = JSON.stringify({
        asset: {version: "2.0"},
        scene: 0,
        scenes: [{nodes: [0], extras: {draw_ranges_merged: {tri: [0, 3]}}}],
        nodes: [{name: "merged", mesh: 0}],
        meshes: [{primitives: [{attributes: {POSITION: 0}, indices: 1, mode: 4}]}],
        accessors: [
            {bufferView: 0, componentType: 5126, count: 3, type: "VEC3"},
            {bufferView: 1, componentType: 5125, count: 3, type: "SCALAR"},
        ],
        bufferViews: [{buffer: 0, byteOffset: 0, byteLength: 36}, {buffer: 0, byteOffset: 36, byteLength: 12}],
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

function makeScene(atRest: number[] = EYE) {
    const heap = new ArrayBuffer(1 << 23);
    let top = 1024;
    const module = {_malloc: (bytes: number) => (top += (bytes + 15) & ~15) - ((bytes + 15) & ~15), _free: () => {}, HEAPU8: new Uint8Array(heap), HEAPU32: new Uint32Array(heap), HEAPF32: new Float32Array(heap)};
    const matrices = new Map<number, Float32Array>();
    let instances = 0;
    let view = EYE;
    const own = {
        addGeometry: () => ++instances,
        addInstance: () => ++instances,
        setInstance: (instance: number, p: number) => void matrices.set(instance, module.HEAPF32.slice(p >> 2, (p >> 2) + 16)),
        loadGlb: () => {
            const instance = ++instances;
            matrices.set(instance, Float32Array.from(atRest));
            return {
                bounds: [0, 0, 0, 1, 1, 0], extras: "",
                animationSet: 0, animations: [{name: "a", duration: 1}], animatedNodes: Int32Array.from([0]),
                geometries: [{geometry: instance, instance, segmentObjects: Int32Array.from([0]), node: 0}],
                objects: {
                    count: 1, ids: ["tri"], names: ["tri"], parents: Int32Array.from([-1]), bounds: Float32Array.from([0, 0, 0, 1, 1, 0]),
                    triangles: Uint32Array.from([1]), segmentOffsets: Uint32Array.from([0, 1]), segments: Uint32Array.from([instance, 0]),
                },
            };
        },
        instanceMatrix: (instance: number) => matrices.get(instance) ?? Float32Array.from(EYE), // (the grid has no model)
        setInstanceMatrix: (instance: number, p: number) => void matrices.set(instance, module.HEAPF32.slice(p >> 2, (p >> 2) + 16)),
        cameraMatrices: () => ({view, proj: EYE}),
        cameraOrbit: (dx: number) => void (view = view.map((v, i) => (i === 12 ? v + dx : v))),
        stats: () => ({drawCalls: 2, gpuCulled: false, trianglesDrawn: 2, trianglesTotal: 2}),
        cameraUpdate: () => false,
        cameraPose: () => ({eye: [-5, 5, 5], target: [0, 0, 0], up: [0, 0, 1], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1}),
    };
    const renderer = new Proxy(own, {get: (target, name) => (target as Record<string | symbol, unknown>)[name] ?? (() => undefined)});

    // The device: the vertices last uploaded, and those of the last mask drawn.
    let uploaded: number[] = [];
    let drawn: number[] | null = null;
    const pass = new Proxy({drawIndexed: () => void (drawn = uploaded)} as Record<string | symbol, unknown>, {get: (t, name) => t[name] ?? (() => {})});
    const made = () => ({createView: () => ({}), destroy: () => {}});
    const device = {
        lost: new Promise(() => {}), destroy: () => {}, limits: {maxBufferSize: 1 << 24},
        queue: {
            writeBuffer: (b: {usage?: number}, _o: number, data: Float32Array) => {
                if (!(b.usage! & BufferUsage.Vertex)) return;
                if (_o === 0) uploaded = Array.from(data);
                else uploaded.splice(_o / 4, data.length, ...data);
            },
            submit: () => {}, onSubmittedWorkDone: () => undefined,
        },
        createShaderModule: () => ({}), createBindGroupLayout: () => ({}), createPipelineLayout: () => ({}), createBindGroup: () => ({}),
        createRenderPipeline: () => ({}), createTexture: made,
        createBuffer: ({usage}: {usage: number}) => ({...made(), usage}),
        createCommandEncoder: () => ({beginRenderPass: () => pass, finish: () => ({})}),
    };
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const canvas = {width: 800, height: 600, remove: () => {}, after: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const Ctor = NativeScene as unknown as new (...args: unknown[]) => Scene;
    const scene = new Ctor({clientWidth: 800, clientHeight: 600}, input, canvas, module, renderer, device);
    /** The one frame that was asked for: the vertices of the outline drawn in it, null when none was. */
    const frame = (): number[] | null => {
        drawn = null;
        const prepared = scene._prepareFrame();
        assert.ok(prepared, "a frame was asked for");
        scene._drawPreparedFrame(prepared.now, false);
        return drawn;
    };
    const place = (n: number, matrix: number[]) => void matrices.set(n, Float32Array.from(matrix));
    return {scene, frame, place};
}

const at = (x: number, y: number, z: number, scale = 1) => [scale, 0, 0, 0, 0, scale, 0, 0, 0, 0, scale, 0, x, y, z, 1];

/** Two elements in one mesh, E1 the triangle and E2 the same one 5 along x, with a gap of no element between. */
function result(scene: Scene, matrix: number[] | null = null) {
    const positions = Float32Array.from([...by(0), ...by(2), ...by(5)]);
    return scene.createResultLayer({
        positions, indices: Uint32Array.from([0, 1, 2, 3, 4, 5, 6, 7, 8]), topology: "triangles", matrix,
        objects: {model: "r", ids: ["E1", "E2"], segments: Uint32Array.from([0, 3, 6, 3]), objectOf: Int32Array.from([0, 1])},
    });
}
const E1 = objectKey("r", "E1"), E2 = objectKey("r", "E2");

test("a selected element of a result is outlined, and only it", () => {
    const {scene, frame} = makeScene();
    result(scene);
    scene.setSelection([E2]);
    assert.deepEqual(frame(), by(5));
    scene.setSelection([E1, E2]);
    assert.deepEqual(frame(), [...by(0), ...by(5)]);
});

test("the outline of an element is where its deformed shape is drawn, as the scale and the step change", () => {
    const {scene, frame} = makeScene();
    const layer = result(scene, at(100, 0, 0));
    scene.setSelection([E2]);
    assert.deepEqual(frame(), by(105));
    const step = new Float32Array(27);
    for (let v = 6; v < 9; v++) step.set([0, 1, 2], v * 3); // E2's own nodes
    layer.setDisplacement(step);
    layer.setInfluence(3);
    assert.deepEqual(frame(), by(105, 3, 6));
    layer.setInfluence(-1);
    assert.deepEqual(frame(), by(105, -1, -2));
    layer.setDisplacement(new Float32Array(27));
    assert.deepEqual(frame(), by(105));
});

test("a hidden element, and a layer that is not shown, have no outline", () => {
    const {scene, frame} = makeScene();
    const layer = result(scene);
    scene.setSelection([E1, E2]);
    frame();
    layer.setVisible(false);
    assert.ok(frame()!.every((v) => v === 0), "triangles of no size");
    layer.setVisible(true);
    assert.deepEqual(frame(), [...by(0), ...by(5)]);
    layer.remove();
    assert.equal(frame(), null);
});

test("a part an animation moves is outlined where it is drawn, from wherever it stood at rest", () => {
    // The file places the node at the origin; the scene's own offset has it drawn at 10.
    const {scene, frame, place} = makeScene(at(10, 0, 0));
    scene.load(triangleGlb(), "m", {sourceName: "m.glb"});
    const instance = 1 + [...Array(50).keys()].findIndex((i) => (scene as unknown as {renderer: {instanceMatrix(n: number): Float32Array}}).renderer.instanceMatrix(i + 1)[12] === 10);
    assert.ok(instance > 0);
    scene.setSelection([objectKey("m", "tri")]);
    assert.deepEqual(frame(), by(0));
    place(instance, at(10, 4, 0));
    scene.invalidate();
    assert.deepEqual(frame(), by(0, 4));
    place(instance, new Array(16).fill(0)); // a pose that takes the part away
    scene.invalidate();
    assert.ok(frame()!.every((v) => v === 0));
});

test("a selection too large to follow has no outline while it moves, and has it again when it stands still", () => {
    const {scene, frame} = makeScene();
    const triangles = Math.ceil(MAX_FOLLOWED_VERTICES / 3) + 1;
    const positions = new Float32Array(triangles * 9);
    for (let t = 0; t < triangles; t++) positions.set(TRIANGLE, t * 9);
    const layer = scene.createResultLayer({
        positions, indices: Uint32Array.from({length: triangles * 3}, (_, i) => i), topology: "triangles",
        objects: {model: "r", ids: ["E1"], segments: Uint32Array.from([0, triangles * 3]), objectOf: Int32Array.from([0])},
    });
    scene.setSelection([E1]);
    assert.ok(frame());
    layer.setDisplacement(new Float32Array(positions.length).fill(1));
    layer.setInfluence(2);
    assert.equal(frame(), null, "it moves");
    scene.invalidate();
    assert.deepEqual(frame()!.slice(0, 9), by(2, 2, 2), "it stands still");
    scene.dispose();
});
