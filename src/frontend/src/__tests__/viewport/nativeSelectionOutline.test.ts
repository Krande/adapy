// The selection outline of the three.js-free viewport, against a stand-in GPU device that counts what
// is drawn: nothing without a selection, only on a change (or when a capture forces it), in the colour
// and at the width given, everything freed -- and on a WebGPU canvas only, never a WebGL context.
import {afterEach, beforeEach, test} from "node:test";
import assert from "node:assert/strict";

import type {GpuDrawDevice} from "@/viewport/adacpp/gpuTypes";
import {NativeSelectionOutline, type OutlinePlane} from "@/viewport/native/nativeSelectionOutline";

const globals = globalThis as unknown as Record<string, unknown>;
const documentBefore = globals.document;
let contexts: string[];

beforeEach(() => {
    contexts = [];
    const context = {configure: () => {}, unconfigure: () => {}, getCurrentTexture: () => ({createView: () => ({}), destroy: () => {}})};
    globals.document = {
        createElement: () => ({
            style: {}, width: 0, height: 0, remove: () => {},
            getContext: (kind: string) => (contexts.push(kind), kind === "webgpu" ? context : null),
        }),
    };
});
afterEach(() => void (globals.document = documentBefore));

function fakeDevice(maxBufferSize = 1 << 20) {
    const seen = {passes: 0, submits: 0, indexed: [] as number[], params: new Float32Array(0) as Float32Array<ArrayBuffer>, live: 0};
    const made = () => (seen.live++, {createView: () => ({}), destroy: () => void seen.live--});
    const pass = {
        setPipeline: () => {}, setBindGroup: () => {}, setVertexBuffer: () => {}, setIndexBuffer: () => {}, end: () => {}, draw: () => {},
        drawIndexed: (n: number) => void seen.indexed.push(n),
    };
    const device: GpuDrawDevice = {
        limits: {maxBufferSize},
        queue: {
            // The uniform block is the one write of its size.
            writeBuffer: (_b, _o, data) => void (data.byteLength === 256 && (seen.params = new Float32Array(data as Float32Array))),
            submit: () => void seen.submits++,
        },
        createShaderModule: () => ({}),
        createBindGroupLayout: () => ({}),
        createPipelineLayout: () => ({}),
        createBindGroup: () => ({}),
        createRenderPipeline: () => ({}),
        createBuffer: made,
        createTexture: made,
        createCommandEncoder: () => ({beginRenderPass: () => (seen.passes++, pass), finish: () => ({})}),
    };
    return {device, seen};
}

const TRIANGLE = {positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]), indices: new Uint32Array([0, 1, 2])};
const EYE = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const WHITE = [1, 1, 1] as const;

function outlineOn(device: GpuDrawDevice) {
    const outline = new NativeSelectionOutline(device, "bgra8unorm");
    const draw = (o: {view?: number[]; planes?: OutlinePlane[]; ratio?: number; color?: readonly [number, number, number]; force?: boolean} = {}) =>
        outline.draw(o.view ?? EYE, EYE, o.planes ?? [], 200, 100, o.ratio ?? 1, o.color ?? WHITE, o.force);
    return {outline, draw};
}

test("nothing is drawn while there is nothing to outline, and the canvas is a WebGPU one", () => {
    const {device, seen} = fakeDevice();
    const {outline, draw} = outlineOn(device);
    assert.deepEqual(contexts, ["webgpu"]);
    assert.equal(draw(), false);
    outline.setGeometry(null);
    assert.equal(draw({force: true}), false);
    assert.equal(seen.passes, 0);
});

test("three passes a change, none for an unchanged frame", () => {
    const {device, seen} = fakeDevice();
    const {outline, draw} = outlineOn(device);
    outline.setGeometry(TRIANGLE);
    assert.equal(draw(), true);
    assert.equal(seen.passes, 3, "mask, row distances, ring");
    assert.deepEqual(seen.indexed, [3]);
    assert.equal(outline.canvas.style.display, "block");
    assert.equal(draw(), true, "still shown");
    assert.equal(seen.submits, 1);

    const moved = [...EYE];
    moved[12] = 1;
    draw({view: moved});
    draw({view: moved, planes: [{normal: [1, 0, 0], constant: 0}]});
    draw({view: moved, color: [1, 0, 0]});
    assert.equal(seen.submits, 4, "the camera, a section plane and the colour each redraw it");
    draw({view: moved, color: [1, 0, 0], force: true});
    assert.equal(seen.submits, 5, "a capture draws it in its own task");
});

test("the colour, the width in device pixels and the planes reach the shaders", () => {
    const {device, seen} = fakeDevice();
    const {outline, draw} = outlineOn(device);
    outline.setGeometry(TRIANGLE);
    draw({ratio: 2, color: [1, 0.5, 0], planes: [{normal: [0, 0, 1], constant: -3}]});
    assert.deepEqual([...seen.params.slice(32, 36)], [0, 0, 1, -3]);
    assert.deepEqual([...seen.params.slice(56, 61)], [1, 0.5, 0, 1, 4], "2 CSS px at ratio 2");
    assert.deepEqual([...new Int32Array(seen.params.buffer).slice(61, 63)], [5, 1], "reach, plane count");
});

test("deselecting hides it, a selection too large to upload is not outlined, and dispose frees everything", () => {
    const {device, seen} = fakeDevice(64);
    const {outline, draw} = outlineOn(device);
    outline.setGeometry(TRIANGLE);
    draw();
    outline.setGeometry(null);
    assert.equal(outline.canvas.style.display, "none");
    assert.equal(outline.active, false);

    const warn = console.warn;
    console.warn = () => {};
    outline.setGeometry({positions: new Float32Array(30), indices: new Uint32Array(9)});
    console.warn = warn;
    assert.equal(draw(), false);

    outline.setGeometry(TRIANGLE);
    draw();
    outline.dispose();
    assert.equal(seen.live, 0, "every buffer and texture destroyed");
});
