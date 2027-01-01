// A NativeScene (the three.js-free viewport) over a stand-in renderer, for tests of where models are
// placed: `glbBounds` answers the box of the next file loaded (`setFileBox`), and every load's offset
// is recorded (`loads`). Import after the browser globals a test needs (panelRealm or its own).
//
// For tests of how much work a load or a frame is: `objectsPerModel` gives each file a root with that
// many drawn objects under it, `calls` counts the renderer's methods as they are called, and
// `tableReads` counts the scene's reads of those files' per-object tables (`segmentOffsets`, `parents`).
//
// For tests of models prepared ahead (viewport/native/glbPrepare.ts): `prepared(offset)` is what a
// worker's `prepareGlb` would answer for the file with that offset, and the renderer's
// `loadPreparedGlb` takes it (and nothing else) -- unless `preparedLoads: false`, a module older
// than that call. `calls.glbBounds` counts the module's reads of a file's box.
//
// `lost` is the GPU device's promise of that name: it resolves when the device is lost.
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

const IDENTITY = Float32Array.from([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]);
const PREPARED_MAGIC = 0x50474c42;
const PREPARED_BYTES = 8 + 9 * 8;

export function nativeSceneStandIn(firstBox: number[], options: {objectsPerModel?: number; preparedLoads?: boolean; lost?: Promise<{message: string; reason?: string}>} = {}) {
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
        glbBounds: () => {
            calls.glbBounds = (calls.glbBounds ?? 0) + 1;
            return fileBox;
        },
    };
    /** The file as a worker would prepare it with `offset`: its box goes with it, as its vertices do. */
    const prepared = (offset: number[], box: number[] = fileBox): Uint8Array => {
        const blob = new Uint8Array(PREPARED_BYTES);
        const view = new DataView(blob.buffer);
        view.setUint32(0, PREPARED_MAGIC, true);
        [...offset, ...box].forEach((v, i) => view.setFloat64(8 + i * 8, v, true));
        return blob;
    };
    /** What reading a file of box `file` with `opts` adds to the renderer, however it is read. */
    const read = (opts: {offset?: number[]}, file: number[]) => {
        loads.push(opts);
        const o = opts.offset ?? [0, 0, 0];
        const box = [0, 1, 2, 3, 4, 5].map((k) => file[k] + o[k % 3]);
        if (perModel > 0) return manyObjects(box);
        return {
            bounds: box, extras: "", adaExtData: "", featureEdges: 0, nodeObjects: false,
            geometries: [{geometry: ++geometry, instance: ++instance, topology: 0, vertexCount: 3, vertexColors: false, featureEdges: false, segmentObjects: Int32Array.from([0])}],
            objects: {
                count: 1, ids: ["a"], names: ["a"], parents: Int32Array.from([-1]), bounds: Float32Array.from(box),
                triangles: new Uint32Array(1), segmentOffsets: Uint32Array.from([0, 1]), segments: Uint32Array.from([instance, 0]),
            },
        };
    };
    const own: Record<string, (...args: never[]) => unknown> = {
        loadGlb: (_p: number, _n: number, opts: {offset?: number[]}) => read(opts, fileBox),
        loadPreparedGlb: (p: number, n: number) => {
            const view = new DataView(heap, p, n);
            if (n !== PREPARED_BYTES || view.getUint32(0, true) !== PREPARED_MAGIC) throw new Error("not a prepared GLB of this build");
            const numbers = Array.from({length: 9}, (_, i) => view.getFloat64(8 + i * 8, true));
            return read({offset: numbers.slice(0, 3)}, numbers.slice(3));
        },
        addGeometry: () => ++geometry,
        addInstance: () => ++instance,
        cameraPose: () => ({eye: [-5, 5, 5], target: [0, 0, 0], up: [0, 0, 1], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1}),
        cameraUpdate: () => false,
        instanceMatrix: () => Float32Array.from([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
        cameraMatrices: () => ({view: IDENTITY, proj: IDENTITY}),
    };
    if (options.preparedLoads === false) delete own.loadPreparedGlb;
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
            // A module older than a call does not have it at all.
            if (name === "loadPreparedGlb" && !fn) return undefined;
            return (...args: unknown[]) => {
                if (typeof name === "string") calls[name] = (calls[name] ?? 0) + 1;
                return fn?.(...args);
            };
        },
    });
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const container = {clientWidth: 800, clientHeight: 600};
    const canvas = {width: 800, height: 600, remove: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: options.lost ?? new Promise(() => {}), destroy: () => {}};
    const Ctor = Scene as unknown as new (...args: unknown[]) => NativeScene;
    const scene = new Ctor(container, input, canvas, module, renderer, device);
    return {scene, loads, calls, tableReads, prepared, setFileBox: (b: number[]) => void (fileBox = b)};
}
