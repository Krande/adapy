// A search hit's "Load" (the attribute search, through the Sources tab's load: `loadPrepared` with
// the real delivery deps) places its geometry exactly as the Files tab's load places a stored file
// (`overlay_file_in_scene`): both go through the one loader (`loadModel`), with the same placement,
// and a model far from the origin is recentred the same way.
//
// The bug: the plugin context's `loadModelFromUrl`, which the Sources tab loads through, set
// `translate: true` where the Files tab left it to the loader. On the three.js-free viewport an
// explicit `translate` reuses the scene's last offset even once its model was unloaded, so geometry
// loaded from a search into an emptied scene kept the previous model's offset and was drawn at its
// raw (large) coordinates -- the 32-bit precision artefacts the recentring exists to prevent.
import assert from "node:assert/strict";
import {test} from "node:test";

await import("../fixtures/panelRealm");
const g = globalThis as unknown as Record<string, unknown>;
g.ResizeObserver ??= class {
    observe() {}
    disconnect() {}
};
g.requestAnimationFrame = () => 1;
g.cancelAnimationFrame = () => {};

const {NativeScene} = await import("@/viewport/native/nativeScene");
const {nativeLoadOptions, useNativeViewport} = await import("@/viewport/native/nativeModel");
const {recentreTranslation} = await import("@/viewport/api/sceneFrame");
const {useOptionsStore} = await import("@/state/optionsStore");
const {useModelState} = await import("@/state/modelState");
const {capabilities} = await import("@/services/capabilities");
const {clearModelJournal, loadedModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {loadPrepared} = await import("@/assets/delivery");
const {realDeliveryDeps} = await import("@/components/asset_browser/assetsTab/delivery");
const {overlay_file_in_scene} = await import("@/utils/scene/handlers/overlay_file_in_scene");
type Scene = import("@/viewport/native/nativeScene").NativeScene;
type Box6 = Parameters<typeof recentreTranslation>[0];

/** A model built in project coordinates: hundreds of kilometres from the origin. */
const FAR_BOX = [400000, 6500000, 10, 400200, 6500040, 50];
/** The model on screen before it: near the origin, so its offset is nowhere near FAR_BOX's. */
const NEAR_BOX = [-5, -5, 0, 5, 5, 3];

/** A NativeScene over a stand-in renderer: `glbBounds` answers the box of the next file loaded,
 *  and every load's offset is recorded (as nativeSceneFrame.test.ts does). */
function makeScene() {
    const heap = new ArrayBuffer(1 << 20);
    const loads: {offset?: number[]}[] = [];
    let fileBox = NEAR_BOX;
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
    const Ctor = NativeScene as unknown as new (...args: unknown[]) => Scene;
    const scene = new Ctor(container, input, canvas, module, renderer, device);
    return {scene, loads, setFileBox: (b: number[]) => void (fileBox = b)};
}

/** What NativeViewport does with the model a load handed over: the same options, the same rule. */
function showHandedOver(scene: Scene, key: string): void {
    const model = useNativeViewport.getState().model;
    assert.ok(model, "the load handed a model to the three.js-free viewport");
    scene.load(model.bytes, key, nativeLoadOptions(model, scene.objects.length > 0));
}

/** The browser around the loads: the three.js-free viewport is up, every fetch answers a GLB's
 *  bytes, and stored blobs stream through the relayed route (no presign). */
function stubBrowser(): () => void {
    const realFetch = globalThis.fetch;
    const files = capabilities.files as unknown as Record<string, unknown>;
    const saved = {supports: files.supports, requestDownloadUrl: files.requestDownloadUrl, blobUrl: files.blobUrl};
    globalThis.fetch = (async () => new Response(new Uint8Array(8))) as typeof fetch;
    files.supports = () => true;
    files.requestDownloadUrl = async () => null;
    files.blobUrl = (scope: string, key: string) => `http://localhost/blobs/${scope}/${key}`;
    useNativeViewport.setState({state: "active", model: null});
    useOptionsStore.setState({lockTranslation: false, autoFit: true});
    useModelState.getState().clearLoadedSources();
    clearModelJournal();
    return () => {
        globalThis.fetch = realFetch;
        Object.assign(files, saved);
        useNativeViewport.setState({state: "off", model: null});
        useModelState.getState().clearLoadedSources();
        clearModelJournal();
    };
}

/** The attribute search's "Load": the Sources tab's load of a published mesh, as the row's own
 *  "Load into scene" makes it (assetsTab/loads.ts), with the real delivery deps. */
async function databaseLoad(subject: string): Promise<void> {
    const deps = realDeliveryDeps((name) => useModelState.getState().loadedSourceNames.has(name));
    const ref = {provider: "prov", collection: "coll", subject, revision: "r1"};
    await loadPrepared(deps, ref, Promise.resolve({url: `http://localhost/mesh/${subject}.glb`, revision: "r1", provider: "prov"}), subject);
}

/** Load a model near the origin and unload it again: the scene is empty, its last offset NEAR's. */
async function loadAndUnloadNearModel(scene: Scene, setFileBox: (b: number[]) => void): Promise<void> {
    setFileBox(NEAR_BOX);
    await overlay_file_in_scene("near.glb");
    showHandedOver(scene, "near");
    assert.equal(scene.unloadSource("near.glb"), true);
    useModelState.getState().unregisterLoadedSource("near.glb");
    setFileBox(FAR_BOX);
}

test("a database load of far-off geometry is recentred exactly like a Files-tab load of it", async () => {
    const restore = stubBrowser();
    try {
        const want = recentreTranslation(FAR_BOX as unknown as Box6, true);

        // The Files tab: a stored GLB far from the origin, into a scene whose last model was unloaded.
        const file = makeScene();
        await loadAndUnloadNearModel(file.scene, file.setFileBox);
        await overlay_file_in_scene("far.glb");
        showHandedOver(file.scene, "far");
        const fileOffset = file.loads[file.loads.length - 1].offset;
        assert.deepEqual(fileOffset, want, "the Files-tab load recentres the far model");

        // The search hit's Load, the same geometry, into a scene left the same way.
        clearModelJournal();
        const db = makeScene();
        await loadAndUnloadNearModel(db.scene, db.setFileBox);
        await databaseLoad("far-node");
        showHandedOver(db.scene, "far");
        const dbOffset = db.loads[db.loads.length - 1].offset;
        assert.deepEqual(dbOffset, fileOffset, "the database load is placed exactly as the file load");
        assert.deepEqual(db.scene.sceneOffset, want);
        const b = db.scene.modelBounds!;
        assert.ok(Math.abs((b[0] + b[3]) / 2) < 1e-6 && Math.abs((b[1] + b[4]) / 2) < 1e-6, "centred over the origin");
    } finally {
        restore();
    }
});

test("a database load goes through the one loader, with the Files tab's placement", async () => {
    const restore = stubBrowser();
    try {
        await overlay_file_in_scene("far.glb");
        await databaseLoad("far-node");
        // Only `loadModel` writes the journal: both loads went through it.
        const [file, db] = loadedModelJournal().entries;
        assert.equal(file.sourceName, "far.glb");
        assert.match(db.sourceName, /far-node/);
        assert.equal(db.placement, file.placement, "both overlay what is on screen");
        assert.equal(db.translate, file.translate, "neither imposes its own recentring rule");
        assert.equal(db.translate, undefined);
    } finally {
        restore();
    }
});

test("several database loads into one scene share its offset", async () => {
    const restore = stubBrowser();
    try {
        const {scene, loads, setFileBox} = makeScene();
        setFileBox(FAR_BOX);
        await databaseLoad("first");
        showHandedOver(scene, "first");
        const first = loads[0].offset;
        assert.deepEqual(first, recentreTranslation(FAR_BOX as unknown as Box6, true));
        // A neighbour a little further along: placed in the first one's frame, not recentred on its own.
        setFileBox([400300, 6500100, 10, 400400, 6500140, 50]);
        await databaseLoad("second");
        showHandedOver(scene, "second");
        assert.deepEqual(loads[1].offset, first);
        assert.deepEqual(scene.sceneOffset, first);
    } finally {
        restore();
    }
});
