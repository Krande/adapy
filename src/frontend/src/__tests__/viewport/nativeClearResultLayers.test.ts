// Clearing the three.js-free viewport takes every result layer off the renderer, those that draw no
// objects too (a result's element edges, its undeformed outline). They used to be only detached:
// the renderer kept drawing them, and their owner's later remove did nothing -- an unloaded FEA
// result left its element edges on screen for good.
import assert from "node:assert/strict";
import {test} from "node:test";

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

const {NativeScene} = await import("@/viewport/native/nativeScene");
type Scene = import("@/viewport/native/nativeScene").NativeScene;

/** A renderer that draws nothing and remembers which instances it still has. */
function makeScene() {
    const heap = new ArrayBuffer(1 << 20);
    const module = {_malloc: () => 1024, _free: () => {}, HEAPU8: new Uint8Array(heap), HEAPU32: new Uint32Array(heap), HEAPF32: new Float32Array(heap)};
    const live = new Set<number>();
    let next = 0;
    const own = {
        addGeometry: () => ++next,
        addInstance: () => {
            const instance = ++next;
            live.add(instance);
            return instance;
        },
        removeInstance: (instance: number) => void live.delete(instance),
        clear: () => live.clear(),
        cameraUpdate: () => false,
        cameraPose: () => ({eye: [-5, 5, 5], target: [0, 0, 0], up: [0, 0, 1], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1}),
    };
    const renderer = new Proxy(own, {get: (target, name) => (target as Record<string | symbol, unknown>)[name] ?? (() => undefined)});
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const container = {clientWidth: 800, clientHeight: 600};
    const canvas = {width: 0, height: 0, remove: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: new Promise(() => {}), destroy: () => {}};
    const S = NativeScene as unknown as new (...args: unknown[]) => Scene;
    return {scene: new S(container, input, canvas, module, renderer, device), live};
}

const TRIANGLE = new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]);

test("clearing the viewport removes the result layers that draw no objects, and they stay removed", () => {
    const {scene, live} = makeScene();
    const before = new Set(live); // the grid and helpers, which a clear keeps
    // A result: its faces (the elements as objects) and its element edges (lines, no objects).
    scene.createResultLayer({
        positions: TRIANGLE, indices: new Uint32Array([0, 1, 2]), topology: "triangles",
        objects: {model: "result", ids: ["E1"], segments: new Uint32Array([0, 3]), objectOf: new Int32Array([0])},
    });
    const edges = scene.createResultLayer({positions: TRIANGLE, indices: new Uint32Array([0, 1, 1, 2, 2, 0]), topology: "lines"});
    assert.equal(live.size, before.size + 2);

    scene.clearModels();
    assert.deepEqual([...live].filter((i) => !before.has(i)), [], "nothing of the result is still drawn");
    // Its owner removing it afterwards (the result's session closing) is harmless.
    edges.remove();
    assert.equal(live.size, before.size);
});
