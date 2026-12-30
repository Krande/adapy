// The selection outline on the three.js-free viewport: of a model drawn away from where it was placed
// (`shiftSource`), and in the frames of a measurement. The real scene and the real outline over a stand-in renderer and GPU device.
// What is compared is the vertices the outline draws in a frame with the matrix the renderer has for
// the model in that same frame.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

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
const {createNativeMeasurer} = await import("@/viewport/native/nativeMeasurer");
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

function makeScene() {
    const heap = new ArrayBuffer(1 << 16);
    const module = {_malloc: () => 1024, _free: () => {}, HEAPU8: new Uint8Array(heap), HEAPU32: new Uint32Array(heap), HEAPF32: new Float32Array(heap)};
    const matrices = new Map<number, Float32Array>();
    let instances = 0;
    let view = EYE;
    const own = {
        loadGlb: () => {
            const instance = ++instances;
            matrices.set(instance, Float32Array.from(EYE));
            return {
                bounds: [0, 0, 0, 1, 1, 0], extras: "",
                geometries: [{geometry: instance, instance, segmentObjects: Int32Array.from([0])}],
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
        lost: new Promise(() => {}), destroy: () => {}, limits: {maxBufferSize: 1 << 20},
        queue: {
            writeBuffer: (b: {usage?: number}, _o: number, data: Float32Array) => void (b.usage! & BufferUsage.Vertex && (uploaded = [...data])),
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
    /** Where the renderer draws the triangle of the model loaded `n`th (from 1). */
    const model = (n: number) => by(...([12, 13, 14].map((i) => matrices.get(n)![i]) as [number, number, number]));
    /** Whether `draw` draws an outline. */
    const outlined = (draw: () => void): boolean => {
        drawn = null;
        draw();
        return drawn !== null;
    };
    return {scene, frame, model, outlined};
}

const ONE = objectKey("m1", "tri"), TWO = objectKey("m2", "tri");
let h: ReturnType<typeof makeScene>;
beforeEach(() => {
    h = makeScene();
    h.scene.load(triangleGlb(), "m1", {sourceName: "one.glb"});
    h.scene.load(triangleGlb(), "m2", {add: true, sourceName: "two.glb"});
});

test("a part selected in a moved model is outlined where the model is drawn", () => {
    h.scene.shiftSource("one.glb", [10, -2, 3]);
    h.scene.setSelection([ONE]);
    const outline = h.frame();
    assert.deepEqual(outline, by(10, -2, 3));
    assert.deepEqual(outline, h.model(1));
});

test("moving the model of a selected part moves the outline in the same frame, there and back", () => {
    h.scene.setSelection([ONE]);
    assert.deepEqual(h.frame(), TRIANGLE);

    let told = 0;
    h.scene.onSelection.add(() => told++);
    const version = h.scene.selectionVersion;
    for (const dx of [10, 25, 0, 4]) {
        h.scene.shiftSource("one.glb", [dx, 0, 0]);
        const outline = h.frame();
        assert.deepEqual(outline, by(dx), "from where it was placed, not added up");
        assert.deepEqual(outline, h.model(1));
    }
    assert.equal(told, 0, "the selection did not change");
    assert.equal(h.scene.selectionVersion, version);
});

test("of two selected models only the moved one's outline moves", () => {
    h.scene.setSelection([ONE, TWO]);
    assert.deepEqual(h.frame(), [...TRIANGLE, ...TRIANGLE]);
    h.scene.shiftSource("two.glb", [10, 0, 0]);
    assert.deepEqual(h.frame(), [...TRIANGLE, ...by(10)]);
    h.scene.shiftSource("two.glb", [0, 0, 0]);
    assert.deepEqual(h.frame(), [...TRIANGLE, ...TRIANGLE]);
});

test("the edges and vertices read for measuring stay where the model was placed", () => {
    h.scene.shiftSource("one.glb", [10, 0, 0]);
    h.scene.setSelection([ONE]);
    h.frame();
    assert.deepEqual([...h.scene.objectVertices(ONE)!], TRIANGLE);
    const xs = [...h.scene.objectFeatureEdges(ONE)!].filter((_, i) => i % 3 === 0);
    assert.deepEqual([Math.min(...xs), Math.max(...xs)], [0, 1]);
});

test("a measured frame has the outline in it, drawn anew for each step, and counted", () => {
    const m = createNativeMeasurer(h.scene);
    m.hold();
    const step = () => [h.outlined(() => m.frame()), m.counts().draws, m.counts().triangles];
    assert.deepEqual(step(), [false, 2, 2], "nothing selected");
    h.scene.setSelection([ONE]);
    // The two models, then the mask (one triangle selected), the row distances and the ring (one triangle each).
    assert.deepEqual([step(), step()], [[true, 5, 5], [true, 5, 5]]);
    for (const [variant, outlined] of [["no-edges", true], ["no-grid", true], ["half-size", true], ["no-faces", false], ["background", false]] as const) {
        const undo = m.apply(variant);
        assert.deepEqual(step(), outlined ? [true, 5, 5] : [false, 2, 2], variant);
        undo();
    }
    assert.deepEqual(step(), [true, 5, 5], "and back");
    m.apply("no-faces");
    m.frame();
    m.dispose(); // in the middle of a part
    assert.deepEqual(h.frame(), TRIANGLE, "the viewport's own next frame has it again");
});
