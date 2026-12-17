// A NativeScene (the three.js-free viewport) over a stand-in renderer, for tests of where models are
// placed: `glbBounds` answers the box of the next file loaded (`setFileBox`), and every load's offset
// is recorded (`loads`). Import after the browser globals a test needs (panelRealm or its own).
//
// For tests of how much work a load or a frame is: `objectsPerModel` gives each file a root with that
// many drawn objects under it, `calls` counts the renderer's methods as they are called, and
// `tableReads` counts the scene's reads of those files' per-object tables (`segmentOffsets`, `parents`).
import type {NativeScene} from "@/viewport/native/nativeScene";

const g = globalThis as unknown as Record<string, unknown>;
g.ResizeObserver ??= class {
    observe() {}
    disconnect() {}
};
g.requestAnimationFrame ??= () => 1;
g.cancelAnimationFrame ??= () => {};

const {NativeScene: Scene} = await import("@/viewport/native/nativeScene");

/** `array`, with its indexed reads counted in `counter.n`. */
function counted<T extends object>(array: T, counter: {n: number}): T {
    return new Proxy(array, {
        get: (target, name) => {
            if (typeof name === "string" && /^\d+$/.test(name)) counter.n++;
            return Reflect.get(target, name);
        },
    });
}

export function nativeSceneStandIn(firstBox: number[], options: {objectsPerModel?: number} = {}) {
    const heap = new ArrayBuffer(1 << 20);
    const loads: {offset?: number[]}[] = [];
    const calls: Record<string, number> = {};
    const tableReads = {n: 0};
    const perModel = options.objectsPerModel ?? 0;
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
            if (perModel > 0) return manyObjects(box);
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
    /** A file of a root and `perModel` drawn objects under it, each one segment of the one geometry. */
    const manyObjects = (box: number[]) => {
        const count = perModel + 1;
        const drawn = Array.from({length: perModel}, (_, i) => i + 1);
        const drawnBy = ++instance;
        // Names in no order, so a sort of them has work to do.
        const names = ["root", ...drawn.map((i) => `part ${(i * 7919) % 1009} ${i}`)];
        const bounds = new Float32Array(count * 6);
        for (let i = 0; i < count; i++) bounds.set(box, i * 6);
        const segments = new Uint32Array(perModel * 2);
        drawn.forEach((_, k) => segments.set([drawnBy, k], k * 2));
        return {
            bounds: box, extras: "", adaExtData: "", featureEdges: 0, nodeObjects: false,
            geometries: [{geometry: ++geometry, instance: drawnBy, topology: 0, vertexCount: 3 * perModel, vertexColors: false, featureEdges: false, segmentObjects: Int32Array.from(drawn)}],
            objects: {
                count, ids: names.map((_, i) => `o${i}`), names, bounds, triangles: new Uint32Array(count), segments,
                parents: counted(Int32Array.from([-1, ...drawn.map(() => 0)]), tableReads),
                // The root draws nothing; object i draws segment i - 1.
                segmentOffsets: counted(Uint32Array.from([0, ...Array.from({length: count}, (_, i) => i)]), tableReads),
            },
        };
    };
    const renderer = new Proxy(own, {
        get: (target, name) => {
            const fn = (target as Record<string | symbol, unknown>)[name] as ((...args: unknown[]) => unknown) | undefined;
            return (...args: unknown[]) => {
                if (typeof name === "string") calls[name] = (calls[name] ?? 0) + 1;
                return fn?.(...args);
            };
        },
    });
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const container = {clientWidth: 800, clientHeight: 600};
    const canvas = {width: 800, height: 600, remove: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: new Promise(() => {}), destroy: () => {}};
    const Ctor = Scene as unknown as new (...args: unknown[]) => NativeScene;
    const scene = new Ctor(container, input, canvas, module, renderer, device);
    return {scene, loads, calls, tableReads, setFileBox: (b: number[]) => void (fileBox = b)};
}
