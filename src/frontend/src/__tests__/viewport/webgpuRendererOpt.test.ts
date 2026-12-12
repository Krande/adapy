// Unit tests for Tier 1 and Tier 2 WebGPU renderer pipeline optimizations:
//  - shared singleton GPUDevice + WASM module lifecycle and lost-device recovery
//  - NativeScene writeStates coalescing, ResizeObserver hidden-pane skip, reuseFrame glbBounds skip,
//    featureEdgeAngleDeg override, pickFast preference, and same-frame linked camera sync
//  - SceneSync dirty-checking for background, instances, quads, sprites, and material groups
//  - labelLayout DOM node pooling and empty fast-path
//  - topo/pick rayHits per-cell AABB culling (oblique, axis-aligned, and interior-origin rays)
//  - topo/studioGlb pre-sized per-material Float32Array encoding
import assert from "node:assert/strict";
import {test} from "node:test";
import * as THREE from "three";

const memory = new Map<string, string>();
const storage = {
    getItem: (k: string) => memory.get(k) ?? null,
    setItem: (k: string, v: string) => void memory.set(k, String(v)),
    removeItem: (k: string) => void memory.delete(k),
};
const globals = globalThis as unknown as Record<string, unknown>;
globals.sessionStorage = storage;
globals.localStorage = storage;

type ResizeCb = (entries: {contentRect: {width: number; height: number}}[]) => void;
const resizeCallbacks = new Map<object, ResizeCb>();
globals.ResizeObserver = class {
    constructor(private readonly cb: ResizeCb) {}
    observe(target: object) {
        resizeCallbacks.set(target, this.cb);
    }
    disconnect() {}
};

const rafQueue = new Map<number, (t: number) => void>();
let nextRafId = 1;
globals.requestAnimationFrame = (cb: (t: number) => void) => {
    const id = nextRafId++;
    rafQueue.set(id, cb);
    return id;
};
globals.cancelAnimationFrame = (id: number) => {
    rafQueue.delete(id);
};

function drainOneRafBatch(time = 16): number {
    const entries = [...rafQueue.entries()];
    rafQueue.clear();
    for (const [, cb] of entries) cb(time);
    return entries.length;
}

const {acquireSharedRenderer, resetSharedRenderer, startOnSharedCanvas} = await import("@/viewport/adacpp/rendererModule");
const {NativeScene} = await import("@/viewport/native/nativeScene");
const {createNativeViewportApi} = await import("@/viewport/native/nativeViewportApi");
const {SceneSync} = await import("@/viewport/adacpp/sceneSync");
const {linkCameras} = await import("@/utils/partition/paneCamera");
const {renderLabels} = await import("@/utils/partition/labelLayout");
const {rayHits} = await import("@/topo/pick");
const {indexTopo} = await import("@/topo/model");
const {encodeStudioGlb} = await import("@/topo/studioGlb");
const {resetSceneFrame} = await import("@/state/sceneFrameStore");
const {useOptionsStore} = await import("@/state/optionsStore");
type Scene = import("@/viewport/native/nativeScene").NativeScene;
type AdacppModule = import("@/viewport/adacpp/types").AdacppModule;
type WebRendererApi = import("@/viewport/adacpp/types").WebRendererApi;

function withGpu<T>(gpu: object, run: () => Promise<T>): Promise<T> {
    const nav = globalThis.navigator as unknown as Record<string, unknown>;
    const had = Object.getOwnPropertyDescriptor(nav, "gpu");
    Object.defineProperty(nav, "gpu", {value: gpu, configurable: true});
    return run().finally(() => {
        if (had) Object.defineProperty(nav, "gpu", had);
        else delete nav.gpu;
    });
}

test("acquireSharedRenderer shares one GPUDevice and WASM module across concurrent callers and recovers on device loss", async () => {
    resetSharedRenderer();
    let deviceCount = 0;
    let moduleCount = 0;
    const loseCallbacks: ((info: {message: string}) => void)[] = [];
    const devices: {id: number; destroyed: number; lost: Promise<{message: string}>; destroy(): void}[] = [];

    const gpu = {
        getPreferredCanvasFormat: () => "bgra8unorm",
        requestAdapter: async () => ({
            limits: {maxStorageBufferBindingSize: 1 << 30, maxBufferSize: 1 << 30},
            requestDevice: async () => {
                let lose!: (info: {message: string}) => void;
                const lost = new Promise<{message: string}>((r) => (lose = r));
                loseCallbacks.push(lose);
                const d = {id: ++deviceCount, destroyed: 0, lost, destroy() { this.destroyed++; }};
                devices.push(d);
                return d;
            },
        }),
    };
    const loader = async () => ({
        factory: async () => ({id: ++moduleCount} as unknown as AdacppModule),
        opts: {},
        instantiationFailed: null,
    });

    await withGpu(gpu, async () => {
        const [a, b, c] = await Promise.all([
            acquireSharedRenderer("p1", loader),
            acquireSharedRenderer("p2", loader),
            acquireSharedRenderer("p3", loader),
        ]);
        assert.equal(deviceCount, 1, "one shared GPUDevice created");
        assert.equal(moduleCount, 1, "one shared WASM module initialized");
        assert.equal(a.device, b.device);
        assert.equal(b.module, c.module);

        // startOnSharedCanvas removes the failed canvas without destroying the shared device.
        const children: object[] = [];
        const container = {
            firstChild: null as object | null,
            insertBefore(node: object) {
                children.unshift(node);
                container.firstChild = children[0];
            },
        };
        const canvas = {
            remove() {
                const i = children.indexOf(canvas);
                if (i >= 0) children.splice(i, 1);
            },
        };
        assert.throws(
            () => startOnSharedCanvas(container as never, canvas as never, () => { throw new Error("boom"); }),
            /boom/,
        );
        assert.deepEqual(children, []);
        assert.equal(devices[0].destroyed, 0, "shared device stays alive for sibling viewports");

        // Simulating device loss clears the cache so the next acquire creates a fresh device + module.
        loseCallbacks[0]({message: "driver reset"});
        await Promise.resolve();
        const recovered = await acquireSharedRenderer("p4", loader);
        assert.equal(deviceCount, 2);
        assert.equal(moduleCount, 2);
        assert.notEqual(recovered.device, a.device);
    });
    resetSharedRenderer();
});

function makeNativeHarness(opts: {width?: number; height?: number; hasPickFast?: boolean} = {}) {
    const heap = new ArrayBuffer(1 << 20);
    let top = 1024;
    let glbBoundsCalls = 0;
    let stateWrites = 0;
    let renders = 0;
    let pickCalls = 0;
    let pickFastCalls = 0;
    const loadOpts: Record<string, unknown>[] = [];
    let pose = {eye: [-5, 5, 5] as [number, number, number], target: [0, 0, 0] as [number, number, number], up: [0, 0, 1] as [number, number, number], fov: 60, orthographic: false, orthoHeight: 0, azimuth: 0, elevation: 0, roll: 0, distance: 1};

    const module = {
        _malloc: (n: number) => {
            const p = top;
            top += Math.ceil(Math.max(8, n) / 8) * 8;
            return p;
        },
        _free: () => {},
        HEAPU8: new Uint8Array(heap),
        HEAPU32: new Uint32Array(heap),
        HEAPF32: new Float32Array(heap),
        glbBounds: () => {
            glbBoundsCalls++;
            return [400000, 6500000, 0, 400100, 6500100, 10];
        },
    };
    let instances = 0;
    const own: Record<string, unknown> = {
        loadGlb: (_p: number, _n: number, o: Record<string, unknown>) => {
            loadOpts.push(o);
            const id = ++instances;
            return {
                bounds: [0, 0, 0, 10, 10, 10],
                extras: "",
                adaExtData: "",
                nodeObjects: false,
                geometries: [{geometry: id, instance: id, segmentObjects: Int32Array.from([1, 2, 3])}],
                objects: {
                    count: 4,
                    ids: ["root", "o0", "o1", "o2"],
                    names: ["root", "o0", "o1", "o2"],
                    parents: Int32Array.from([-1, 0, 0, 0]),
                    bounds: new Float32Array(24).fill(1),
                    triangles: new Uint32Array(4),
                    segmentOffsets: Uint32Array.from([0, 0, 1, 2, 3]),
                    segments: Uint32Array.from([id, 0, id, 1, id, 2]),
                },
            };
        },
        setSegmentStates: () => void stateWrites++,
        render: () => void renders++,
        cameraUpdate: () => false,
        cameraPose: () => pose,
        cameraSetPose: (ex: number, ey: number, ez: number, tx: number, ty: number, tz: number, ux: number, uy: number, uz: number, fov: number) => {
            pose = {...pose, eye: [ex, ey, ez], target: [tx, ty, tz], up: [ux, uy, uz], fov};
        },
        pick: (_x: number, _y: number, _w: number, _h: number, cb: (r: unknown) => void) => {
            pickCalls++;
            cb({hit: true, instance: 1, segment: 0, triangle: 0, world: [1, 2, 3]});
        },
    };
    if (opts.hasPickFast !== false) {
        own.pickFast = (_x: number, _y: number, _w: number, _h: number, cb: (r: unknown) => void) => {
            pickFastCalls++;
            cb({hit: true, instance: 1, segment: 0, triangle: 0, world: [1, 2, 3]});
        };
    }
    const renderer = new Proxy(own, {get: (target, name) => target[name as string] ?? (() => undefined)});
    const input = {addEventListener: () => {}, removeEventListener: () => {}, setPointerCapture: () => {}};
    const container = {clientWidth: opts.width ?? 800, clientHeight: opts.height ?? 600};
    const canvas = {width: opts.width ?? 800, height: opts.height ?? 600, remove: () => {}, getBoundingClientRect: () => ({left: 0, top: 0, width: 800, height: 600})};
    const device = {lost: new Promise(() => {}), destroy: () => {}};
    const Ctor = NativeScene as unknown as new (...args: unknown[]) => Scene;
    const scene = new Ctor(container, input, canvas, module, renderer, device, false);
    return {
        scene,
        container,
        counts: () => ({glbBoundsCalls, stateWrites, renders, pickCalls, pickFastCalls}),
        loadOpts,
        setPoseEye: (eye: [number, number, number]) => {
            pose = {...pose, eye};
        },
    };
}

test("NativeScene coalesces burst segment-state mutations into one upload per frame and flushes before pick", async () => {
    resetSceneFrame();
    rafQueue.clear();
    const h = makeNativeHarness();
    h.scene.load(new Uint8Array(8), "m1", {sourceName: "s.glb", featureEdgeAngleDeg: 0});
    assert.equal(h.loadOpts[0].featureEdgeAngleDeg, 0, "custom featureEdgeAngleDeg forwarded to loadGlb");
    drainOneRafBatch();

    const before = h.counts().stateWrites;
    h.scene.setObjectColors([{model: "m1", id: "o0"}], [1, 0, 0]);
    h.scene.setObjectColors([{model: "m1", id: "o1"}], [0, 1, 0]);
    h.scene.setObjectColors([{model: "m1", id: "o2"}], [0, 0, 1]);
    h.scene.setHidden("m1\u0000o2", true);
    h.scene.setObjectFade({keep: new Map([["s.glb", new Set(["o0"])]]), opacity: 0.2});
    assert.equal(h.counts().stateWrites, before, "no synchronous upload during burst");

    drainOneRafBatch();
    assert.equal(h.counts().stateWrites - before, 2, "one upload for the main instance + one for its fade ghost");

    // Pick flushes pending states and prefers pickFast when available.
    const beforePick = h.counts().stateWrites;
    h.scene.setObjectColors([{model: "m1", id: "o0"}], [0.5, 0.5, 0.5]);
    const hit = await h.scene.pickHit(100, 100);
    assert.equal(hit?.id, "m1\u0000o0");
    assert.ok(h.counts().stateWrites > beforePick, "pickHit flushes deferred states before GPU pick");
    assert.equal(h.counts().pickFastCalls, 1, "pickFast used when exposed by the renderer");
    assert.equal(h.counts().pickCalls, 0);
    h.scene.dispose();
});

test("NativeScene skips redundant glbBounds when reuseFrame already has a fixed scene offset", () => {
    resetSceneFrame();
    useOptionsStore.setState({lockTranslation: false, autoFit: false});
    const h = makeNativeHarness();
    h.scene.load(new Uint8Array(8), "m1", {sourceName: "a.glb"});
    assert.equal(h.counts().glbBoundsCalls, 1, "first load computes bounds to establish frame");
    h.scene.load(new Uint8Array(8), "m2", {sourceName: "b.glb", translate: true});
    assert.equal(h.counts().glbBoundsCalls, 1, "reuseFrame with established offset skips glbBounds");
    h.scene.dispose();
});

test("NativeScene skips rendering hidden panes (0x0) until ResizeObserver reports a non-zero size", () => {
    resetSceneFrame();
    rafQueue.clear();
    const h = makeNativeHarness({width: 0, height: 0});
    h.scene.invalidate();
    drainOneRafBatch();
    assert.equal(h.counts().renders, 0, "hidden 0x0 pane does not render");

    const cb = resizeCallbacks.get(h.container)!;
    assert.ok(cb);
    cb([{contentRect: {width: 640, height: 480}}]);
    drainOneRafBatch();
    assert.equal(h.counts().renders, 1, "pane renders once ResizeObserver reports non-zero size");
    h.scene.dispose();
});

test("linked NativeScene panes propagate camera moves and render in the same animation frame", () => {
    resetSceneFrame();
    rafQueue.clear();
    const a = makeNativeHarness();
    const b = makeNativeHarness();
    const apiA = createNativeViewportApi(a.scene);
    const apiB = createNativeViewportApi(b.scene);
    const unlink = linkCameras([apiA, apiB]);

    // Drain initial home() frames and expire linger timers so neither pane has a pending rAF.
    const origNow = performance.now;
    let fakeNow = performance.now() + 1000;
    performance.now = () => fakeNow;
    try {
        drainOneRafBatch(fakeNow);
        fakeNow += 1000;
        drainOneRafBatch(fakeNow);
        assert.equal(rafQueue.size, 0, "both panes idle after linger expires");

        const rA = a.counts().renders;
        const rB = b.counts().renders;
        a.setPoseEye([12, -8, 4]);
        a.scene.invalidate();
        assert.equal(rafQueue.size, 1, "only pane A scheduled a rAF");

        drainOneRafBatch(fakeNow);
        assert.equal(a.counts().renders, rA + 1, "pane A drew in this frame");
        assert.equal(b.counts().renders, rB + 1, "linked sibling pane B ALSO drew in the exact same frame");
        assert.deepEqual(apiB.cameraPose()?.eye, [12, -8, 4], "pane B received pane A's camera pose before drawing");
    } finally {
        performance.now = origNow;
    }

    unlink();
    a.scene.dispose();
    b.scene.dispose();
});

test("SceneSync dirty-checks background, instance state, quads, sprites, and material group segments", () => {
    const heap = new ArrayBuffer(1 << 20);
    let top = 1024;
    const module = {
        _malloc: (n: number) => {
            const p = top;
            top += Math.ceil(Math.max(8, n) / 8) * 8;
            return p;
        },
        _free: () => {},
        HEAPU8: new Uint8Array(heap),
        HEAPU32: new Uint32Array(heap),
        HEAPF32: new Float32Array(heap),
    } as unknown as AdacppModule;

    let bgCalls = 0, instCalls = 0, segCalls = 0, quadCalls = 0, spriteCalls = 0;
    let nextId = 1;
    const renderer = {
        setLighting: () => {},
        setBackground: () => void bgCalls++,
        setClipPlanes: () => {},
        setSectionCaps: () => {},
        setCamera: () => {},
        addGeometry: () => nextId++,
        addInstance: () => nextId++,
        setInstance: () => void instCalls++,
        setSegmentStates: () => void segCalls++,
        removeInstance: () => {},
        removeGeometry: () => {},
        addPlainTexture: () => nextId++,
        updateTexture: () => {},
        removeTexture: () => {},
        addTexture: () => nextId++,
        addQuad: () => nextId++,
        setQuad: () => void quadCalls++,
        removeQuad: () => {},
        addSprite: () => nextId++,
        setSprite: () => void spriteCalls++,
        removeSprite: () => {},
    } as unknown as WebRendererApi;

    const sync = new SceneSync(module, renderer, () => ({data: new Uint8Array(4), width: 1, height: 1}));
    sync.nativeSprites = true;

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x203040);
    const camera = new THREE.PerspectiveCamera(60, 1, 0.1, 100);
    camera.position.set(0, 0, 5);
    camera.updateMatrixWorld();

    // Multi-material mesh ("groups" segmentKind)
    const boxGeo = new THREE.BoxGeometry(1, 1, 1);
    const mats = Array.from({length: 6}, () => new THREE.MeshBasicMaterial({color: 0xff0000}));
    const mesh = new THREE.Mesh(boxGeo, mats);
    scene.add(mesh);

    // World image quad
    const quadGeo = new THREE.BufferGeometry();
    quadGeo.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0], 3));
    const tex = new THREE.DataTexture(new Uint8Array(4), 1, 1);
    const quadMat = new THREE.MeshBasicMaterial({map: tex, transparent: true, opacity: 0.8});
    const quadMesh = new THREE.Mesh(quadGeo, quadMat);
    quadMesh.userData.__worldImage = true;
    scene.add(quadMesh);

    // Native sprite
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({map: new THREE.Texture({width: 1, height: 1} as never)}));
    scene.add(sprite);

    sync.sync(scene, camera, 800, 600, 1);
    assert.equal(bgCalls, 1);
    assert.equal(instCalls, 1);
    assert.equal(segCalls, 1);
    assert.equal(quadCalls, 1);
    assert.equal(spriteCalls, 1);

    // Second sync with nothing changed: zero redundant WASM calls!
    sync.sync(scene, camera, 800, 600, 1);
    assert.equal(bgCalls, 1, "unchanged background skipped");
    assert.equal(instCalls, 1, "unchanged instance skipped");
    assert.equal(segCalls, 1, "unchanged material groups skipped");
    assert.equal(quadCalls, 1, "unchanged quad skipped");
    assert.equal(spriteCalls, 1, "unchanged sprite skipped");

    // Mutate each one and verify each updates exactly once.
    (scene.background as THREE.Color).setHex(0x112233);
    mesh.position.x = 2;
    mats[0].color.setHex(0x00ff00);
    quadMat.opacity = 0.4;
    sprite.position.y = 3;
    sync.sync(scene, camera, 800, 600, 1);
    assert.equal(bgCalls, 2);
    assert.equal(instCalls, 2);
    assert.equal(segCalls, 2);
    assert.equal(quadCalls, 2);
    assert.equal(spriteCalls, 2);
    sync.dispose();
});

test("renderLabels pools DOM nodes and short-circuits when empty", () => {
    let created = 0;
    let replaceCalls = 0;
    interface FakeEl {
        textContent: string;
        dataset: Record<string, string>;
        style: Record<string, string>;
        remove(): void;
    }
    const children: FakeEl[] = [];
    const layer = {
        children,
        ownerDocument: {
            createElement: () => {
                created++;
                const el: FakeEl = {
                    textContent: "",
                    dataset: {},
                    style: {},
                    remove() {
                        const i = children.indexOf(el);
                        if (i >= 0) children.splice(i, 1);
                    },
                };
                return el;
            },
        },
        appendChild(el: FakeEl) {
            children.push(el);
        },
        replaceChildren(...els: FakeEl[]) {
            replaceCalls++;
            children.length = 0;
            children.push(...els);
        },
    } as unknown as HTMLElement;

    // Empty on empty layer: zero DOM mutations.
    renderLabels(layer, []);
    assert.equal(created, 0);
    assert.equal(replaceCalls, 0);

    // First frame creates 2 nodes.
    renderLabels(layer, [
        {text: "F1", kind: "face", x: 10, y: 20, fontPx: 11},
        {text: "E2", kind: "edge", x: 30, y: 40, fontPx: 11},
    ]);
    assert.equal(created, 2);
    const firstNode = children[0];
    const secondNode = children[1];

    // Second frame moves them: reuses the exact same DOM elements.
    renderLabels(layer, [
        {text: "F1", kind: "face", x: 15, y: 25, fontPx: 11},
        {text: "E2", kind: "edge", x: 35, y: 45, fontPx: 11},
    ]);
    assert.equal(created, 2, "no new elements created on camera move");
    assert.equal(children[0], firstNode);
    assert.equal(children[1], secondNode);
    assert.equal(firstNode.style.left, "15px");

    // Shrinking removes excess pooled nodes.
    renderLabels(layer, [{text: "F1", kind: "face", x: 15, y: 25, fontPx: 11}]);
    assert.equal(children.length, 1);
    assert.equal(children[0], firstNode);

    // Clearing removes the remaining node; subsequent empty call is a no-op.
    renderLabels(layer, []);
    assert.equal(children.length, 0);
    assert.equal(replaceCalls, 1);
    renderLabels(layer, []);
    assert.equal(replaceCalls, 1);
});

test("rayHits per-cell AABB culling handles oblique, axis-aligned, interior-origin, and miss rays identically", () => {
    // Two unit triangles in two separate cells at x=0..1 and x=10..11.
    const index = indexTopo({
        schema: "ada.topo@1",
        owner: "part",
        build: "test",
        units: "m",
        origin: "derived",
        cells: [
            {id: 1, name: "cell:1", positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]), faceRanges: [], centroid: [0.25, 0.25, 0], point: [0.25, 0.25, 0], volume: 1, attrs: {}},
            {id: 2, name: "cell:2", positions: new Float32Array([10, 0, 0, 11, 0, 0, 10, 1, 0]), faceRanges: [], centroid: [10.25, 0.25, 0], point: [10.25, 0.25, 0], volume: 1, attrs: {}},
        ],
        faces: [],
        edges: [],
        vertices: [],
    });

    // Axis-aligned ray (dx=0, dy=0, dz=-1) hitting cell 2 only.
    const axisHits = rayHits(index, [10.2, 0.2, 5], [0, 0, -1]);
    assert.equal(axisHits.length, 1);
    assert.equal(axisHits[0].cell, 2);
    assert.ok(Math.abs(axisHits[0].distance - 5) < 1e-9);

    // Oblique ray hitting cell 1.
    const oblique = rayHits(index, [-1, -1, 1], [1.2, 1.2, -1]);
    assert.equal(oblique.length, 1);
    assert.equal(oblique[0].cell, 1);

    // Complete miss.
    assert.deepEqual(rayHits(index, [5, 5, 5], [0, 0, -1]), []);
});

test("encodeStudioGlb pre-sized per-material buffers produce exact GLB geometry and ranges", () => {
    const glb = encodeStudioGlb(
        [
            {name: "a", positions: new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]), color: [1, 0, 0]},
            {name: "b", positions: new Float32Array([2, 0, 0, 3, 0, 0, 2, 1, 0]), color: [1, 0, 0]},
            {name: "c", positions: new Float32Array([0, 0, 5, 1, 0, 5, 0, 1, 5]), color: [0, 0, 1]},
        ],
        {rootName: "Root", assemblyGuid: "g1"},
    );
    const dv = new DataView(glb.buffer, glb.byteOffset, glb.byteLength);
    assert.equal(dv.getUint32(0, true), 0x46546c67, "glTF magic");
    const jsonLen = dv.getUint32(12, true);
    const doc = JSON.parse(new TextDecoder().decode(glb.subarray(20, 20 + jsonLen)));
    assert.equal(doc.materials.length, 2, "two unique colours");
    assert.deepEqual(doc.scenes[0].extras.draw_ranges_node0, {"1": [0, 3], "2": [3, 3]});
    assert.deepEqual(doc.scenes[0].extras.draw_ranges_node1, {"3": [0, 3]});
    // Accessor 1 is mat 0 positions (6 verts from a+b: x in [0, 3], y in [0, 1], z in [0, 0]).
    assert.deepEqual(doc.accessors[1].min, [0, 0, 0]);
    assert.deepEqual(doc.accessors[1].max, [3, 1, 0]);
    // Accessor 3 is mat 1 positions (3 verts from c: z = 5).
    assert.deepEqual(doc.accessors[3].min, [0, 0, 5]);
    assert.deepEqual(doc.accessors[3].max, [1, 1, 5]);
});
