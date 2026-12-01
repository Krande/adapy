// A NativeScene (the three.js-free viewport) over a stand-in renderer, for tests of where models are
// placed: `glbBounds` answers the box of the next file loaded (`setFileBox`), and every load's offset
// is recorded (`loads`). Import after the browser globals a test needs (panelRealm or its own).
import type {NativeScene} from "@/viewport/native/nativeScene";

const g = globalThis as unknown as Record<string, unknown>;
g.ResizeObserver ??= class {
    observe() {}
    disconnect() {}
};
g.requestAnimationFrame ??= () => 1;
g.cancelAnimationFrame ??= () => {};

const {NativeScene: Scene} = await import("@/viewport/native/nativeScene");

export function nativeSceneStandIn(firstBox: number[]) {
    const heap = new ArrayBuffer(1 << 20);
    const loads: {offset?: number[]}[] = [];
    let fileBox = firstBox;
    let geometry = 0;
    let instance = 0;
    const module = {
        _malloc: () => 1024, _free: () => {},
        HEAPU8: new Uint8Array(heap), HEAPU32: new Uint32Array(heap), HEAPF32: new Float32Array(heap),
        glbBounds: () => fileBox,
    };
    const own = {
        loadGlb: (_p: number, _n: number, opts: {offset?: number[]}) => {
            loads.push(opts);
            const o = opts.offset ?? [0, 0, 0];
            const box = [0, 1, 2, 3, 4, 5].map((k) => fileBox[k] + o[k % 3]);
            return {
                bounds: box, extras: "", adaExtData: "", featureEdges: 0, nodeObjects: false,
                geometries: [{geometry: ++geometry, instance: ++instance, topology: 0, vertexCount: 3, vertexColors: false, featureEdges: false, segmentObjects: Int32Array.from([0])}],
                objects: {
                    count: 1, ids: ["a"], names: ["a"], parents: Int32Array.from([-1]), bounds: Float32Array.from(box),
                    triangles: new Uint32Array(1), segmentOffsets: Uint32Array.from([0, 1]), segments: Uint32Array.from([instance, 0]),
                },
            };
        },
        addGeometry: () => ++geometry,
        addInstance: () => ++instance,
        cameraPose: () => ({eye: [-5, 5, 5], target: [0, 0, 0], up: [0, 0, 1], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1}),
        cameraUpdate: () => false,
    };
    const renderer = new Proxy(own, {get: (target, name) => (target as Record<string | symbol, unknown>)[name] ?? (() => undefined)});
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const container = {clientWidth: 800, clientHeight: 600};
    const canvas = {width: 800, height: 600, remove: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: new Promise(() => {}), destroy: () => {}};
    const Ctor = Scene as unknown as new (...args: unknown[]) => NativeScene;
    const scene = new Ctor(container, input, canvas, module, renderer, device);
    return {scene, loads, setFileBox: (b: number[]) => void (fileBox = b)};
}
