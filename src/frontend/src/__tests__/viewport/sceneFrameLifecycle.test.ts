// The scene frame (state/sceneFrameStore): one offset, owned in one place, for both viewports and
// every kind of work. world = model + offset.
//
//   established by the first content placed into an empty frame;
//   reused while content that depends on it is on screen;
//   released when the last of it leaves, by any route (per-model unload, Remove all, a replace);
//   held regardless of content only by an explicit pin with a reason (the cell builder, the
//   bulk-load view, a renderer switch, a load replacing its own result in place).
//
// The three.js-free viewport runs over a stand-in renderer (fixtures/nativeSceneStandIn). The
// three.js viewport's loader places through the same `placeInSceneFrame` call
// (sceneHelpers/setupModelLoader, pinned below), so it is driven here through that call with the
// arguments the loader passes; its GLTF parse needs a browser.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {dirname, join} from "node:path";
import {beforeEach, test} from "node:test";
import {fileURLToPath} from "node:url";

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const frame = await import("@/state/sceneFrameStore");
const {useModelState} = await import("@/state/modelState");
const {useOptionsStore} = await import("@/state/optionsStore");
const {recentreTranslation} = await import("@/viewport/api/sceneFrame");
const {nativeLoadOptions, useNativeViewport} = await import("@/viewport/native/nativeModel");
const {joinsFrame, loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
const {clearModelJournal, loadedModelJournal, replayModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {clearScene} = await import("@/utils/scene/handlers/clear_scene");
const {useCellBuilderStore} = await import("@/state/cellBuilderStore");
const {releaseCellBuilderFrame} = await import("@/state/cellbuilder/cellFrame");
const {beginBulkLoad, endBulkLoad} = await import("@/utils/scene/loadingView");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {placeResultMesh} = await import("@/utils/scene/fea/streaming/layerSession");
const {measurePoint} = await import("@/utils/measure/measureController");
const {modelPoint} = await import("@/plugins/scenePicks");
type Scene = import("@/viewport/native/nativeScene").NativeScene;
type Box6 = Parameters<typeof recentreTranslation>[0];

const src = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const read = (rel: string) => readFileSync(join(src, rel), "utf8").replace(/\r\n/g, "\n");

/** Project coordinates: hundreds of kilometres from the origin. */
const FAR = [400000, 6500000, 10, 400200, 6500040, 50];
/** A neighbour of FAR's, a little further along. */
const NEXT = [400300, 6500100, 10, 400400, 6500140, 50];
/** Another project altogether. */
const ELSEWHERE = [-120000, 7100000, 0, -119900, 7100030, 20];
const recentred = (box: number[]) => recentreTranslation(box as unknown as Box6, true);

/** The three.js viewport's placement, exactly as its loader calls it (setupModelLoader). */
function threePlace(box: number[], translate: boolean): number[] {
    return frame.placeInSceneFrame(box as unknown as Box6, {zIsUp: true, locked: useOptionsStore.getState().lockTranslation, reuse: translate});
}

/** A source registered as loaded / unloaded, as the loaders and unloads do (state/modelState). */
const loaded = (name: string) => useModelState.getState().registerLoadedSourceName(name);
const unloaded = (name: string) => void useModelState.getState().unregisterLoadedSource(name);

beforeEach(() => {
    useModelState.getState().clearLoadedSources();
    frame.resetSceneFrame();
    clearModelJournal();
    useOptionsStore.setState({lockTranslation: false, autoFit: true});
});

// --- the lifecycle, on either viewport ------------------------------------------------------------

test("three.js: the first load establishes the frame, a second one joins it", () => {
    assert.deepEqual(threePlace(FAR, joinsFrame({}, true)), recentred(FAR), "a replace into an empty frame recentres");
    loaded("a.glb");
    assert.deepEqual(threePlace(NEXT, joinsFrame({}, false)), recentred(FAR), "an overlay joins it");
    loaded("b.glb");
    assert.deepEqual(frame.sceneOffset(), recentred(FAR));
    assert.deepEqual(useModelState.getState().translation?.toArray(), recentred(FAR), "the three.js mirror follows the frame");
});

test("native: the first load establishes the frame, a second one joins it", () => {
    const {scene, loads, setFileBox} = nativeSceneStandIn(FAR);
    scene.load(new Uint8Array(8), "a");
    loaded("a.glb");
    setFileBox(NEXT);
    scene.load(new Uint8Array(8), "b", {add: true, translate: true});
    assert.deepEqual(loads[0].offset, recentred(FAR));
    assert.deepEqual(loads[1].offset, recentred(FAR), "two loads share one offset");
});

test("three.js: unloading the last model releases the frame; the next load recentres on itself", () => {
    threePlace(FAR, true);
    loaded("a.glb");
    unloaded("a.glb");
    assert.equal(frame.sceneOffset(), null, "released with the last loaded source");
    assert.deepEqual(threePlace(ELSEWHERE, true), recentred(ELSEWHERE), "an overlay into the emptied scene starts afresh");
});

test("native: unloading the last model releases the frame; the next load recentres on itself", () => {
    const {scene, loads, setFileBox} = nativeSceneStandIn(FAR);
    scene.load(new Uint8Array(8), "a", {translate: true});
    loaded("a.glb");
    scene.unloadSource("a.glb");
    unloaded("a.glb");
    setFileBox(ELSEWHERE);
    scene.load(new Uint8Array(8), "b", {translate: true});
    assert.deepEqual(loads[1].offset, recentred(ELSEWHERE));
});

test("unloading one of two keeps the frame for the other", () => {
    threePlace(FAR, false);
    loaded("a.glb");
    threePlace(NEXT, true);
    loaded("b.glb");
    unloaded("a.glb");
    assert.deepEqual(frame.sceneOffset(), recentred(FAR), "b still depends on it");
    assert.deepEqual(threePlace(ELSEWHERE, true), recentred(FAR), "and what joins b lands beside it");
});

test("Remove all (clearScene) releases the frame on either viewport", async () => {
    threePlace(FAR, false);
    loaded("a.glb");
    await clearScene({reason: "remove all"});
    assert.equal(frame.sceneOffset(), null);
    const {scene, loads} = nativeSceneStandIn(ELSEWHERE);
    scene.load(new Uint8Array(8), "b", {translate: true});
    assert.deepEqual(loads[0].offset, recentred(ELSEWHERE), "what comes next starts a fresh frame");
});

test("a locked translation draws models where their files put them, and the frame says so", () => {
    useOptionsStore.setState({lockTranslation: true});
    assert.deepEqual(threePlace(FAR, false), [0, 0, 0]);
    assert.deepEqual(frame.sceneOffset(), [0, 0, 0]);
});

// --- pins ---------------------------------------------------------------------------------------

test("a pinned frame survives the scene emptying, and goes when the pin does", () => {
    threePlace(FAR, false);
    loaded("a.glb");
    const release = frame.pinSceneFrame("test mode");
    unloaded("a.glb");
    assert.deepEqual(frame.sceneOffset(), recentred(FAR), "the pin holds it");
    assert.deepEqual(threePlace(ELSEWHERE, false), recentred(FAR), "even a replace joins a pinned frame");
    loaded("b.glb");
    release();
    assert.deepEqual(frame.sceneOffset(), recentred(FAR), "content holds it after the pin");
    unloaded("b.glb");
    assert.equal(frame.sceneOffset(), null);
});

test("cell builder: its cells pin the frame while the model is open, through Remove all, until it closes", async () => {
    useCellBuilderStore.setState({cells: {c: {id: "c", name: "A", kind: "cell", origin: [400000, 6500000, 10], size: [200, 40, 40]}}} as never);
    useCellBuilderStore.getState().recenterModel();
    const t = frame.sceneOffset();
    assert.ok(t, "the builder centres the frame on its cells");
    assert.deepEqual(frame.sceneFramePinReasons(), ["cell builder"]);
    await clearScene({reason: "remove all", keepProcedural: true});
    assert.deepEqual(frame.sceneOffset(), t, "an empty scene keeps the builder's frame");
    const {scene, loads} = nativeSceneStandIn(ELSEWHERE);
    scene.load(new Uint8Array(8), "result");
    assert.deepEqual(loads[0].offset, [...t!], "a compile result lands in the cells' frame");
    releaseCellBuilderFrame();
    assert.deepEqual(frame.sceneFramePinReasons(), []);
    useCellBuilderStore.setState({cells: {}} as never);
});

test("cell builder: an open model with no cells holds no frame", () => {
    useCellBuilderStore.setState({cells: {}} as never);
    useCellBuilderStore.getState().recenterModel();
    assert.equal(frame.sceneOffset(), null);
    assert.deepEqual(frame.sceneFramePinReasons(), []);
});

test("bulk-load view: the saved view's frame is pinned before the first model, which then holds it", () => {
    const poses: number[][] = [];
    const offViewport = setActiveViewport({kind: "native", setCameraPose: (eye: number[]) => void poses.push(eye), clearModels() {}} as never);
    try {
        const view = {v: 1 as const, translation: [-400100, -6500020, -8] as [number, number, number], position: [0, -50, 20] as [number, number, number], target: [0, 0, 0] as [number, number, number], up: [0, 0, 1] as [number, number, number]};
        const session = beginBulkLoad("scope", "project", {view, save: false});
        assert.deepEqual(frame.sceneOffset(), view.translation, "the frame the view was saved in");
        assert.deepEqual(frame.sceneFramePinReasons(), ["loading view"]);
        const {scene, loads, setFileBox} = nativeSceneStandIn(NEXT);
        setFileBox(NEXT);
        scene.load(new Uint8Array(8), "first", {translate: true});
        assert.deepEqual(loads[0].offset, view.translation, "the first model lands in it");
        assert.deepEqual(frame.sceneFramePinReasons(), [], "from then on the model holds the frame");
        loaded("first.glb");
        endBulkLoad(session);
        assert.deepEqual(frame.sceneOffset(), view.translation);
    } finally {
        offViewport();
    }
});

test("bulk-load view: a load that brings nothing lets the view's frame go at its end", () => {
    const offViewport = setActiveViewport({kind: "native", setCameraPose() {}, clearModels() {}} as never);
    try {
        const session = beginBulkLoad("scope", "p2", {view: {v: 1, translation: [1, 2, 3], position: [0, 0, 5], target: [0, 0, 0], up: [0, 0, 1]}, save: false});
        assert.deepEqual(frame.sceneOffset(), [1, 2, 3]);
        endBulkLoad(session);
        assert.equal(frame.sceneOffset(), null);
    } finally {
        offViewport();
    }
});

// --- results and overlays -------------------------------------------------------------------------

/** A result mesh as the FEA layer session reads it: two triangles' corners at `box`. */
function resultMesh(box: number[]) {
    const [x0, y0, z0, x1, y1, z1] = box;
    return {positions: Float32Array.from([x0, y0, z0, x1, y0, z0, x1, y1, z1]), indices: null, topology: "triangles", matrix: Float32Array.from([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])} as never;
}

test("an FEA result opened on its model joins the model's frame; on an empty scene it recentres", () => {
    threePlace(FAR, false);
    loaded("model.glb");
    const joined = placeResultMesh(resultMesh(NEXT)) as unknown as {matrix: Float32Array};
    assert.deepEqual([...joined.matrix.subarray(12, 15)], recentred(FAR), "the result is drawn by the model's offset");
    useModelState.getState().clearLoadedSources();
    const alone = placeResultMesh(resultMesh(ELSEWHERE)) as unknown as {matrix: Float32Array};
    const want = recentred(ELSEWHERE).map((v) => Math.fround(v));
    assert.deepEqual([...alone.matrix.subarray(12, 15)], want, "a result alone is recentred on itself");
});

test("a diff overlay is drawn in the frame on screen (apply_viewer_ops)", () => {
    const ops = read("utils/scene/apply_viewer_ops.ts");
    assert.match(ops, /const offset = sceneOffset\(\);\s*\n\s*if \(offset\) group\.position\.set\(offset\[0\], offset\[1\], offset\[2\]\)/);
});

// --- the load path, a replace in place, and a renderer switch -----------------------------------

/** The three.js-free viewport up, every fetch answering a GLB's bytes. */
function nativeUp(): () => void {
    const realFetch = globalThis.fetch;
    globalThis.fetch = (async () => new Response(new Uint8Array(8))) as typeof fetch;
    useNativeViewport.setState({state: "active", model: null});
    return () => {
        globalThis.fetch = realFetch;
        useNativeViewport.setState({state: "off", model: null});
    };
}

/** What NativeViewport does with the model a load handed over. */
function show(scene: Scene, key: string): void {
    const model = useNativeViewport.getState().model!;
    scene.load(model.bytes, key, nativeLoadOptions(model, scene.objects.length > 0));
}

test("a compile result replacing its own source (the only one loaded) keeps its place", async () => {
    const down = nativeUp();
    try {
        const {scene, loads, setFileBox} = nativeSceneStandIn(FAR);
        // The stand-in is the viewport on screen: the result's own earlier load leaves it first.
        const offViewport = setActiveViewport({kind: "native", unloadSource: (n: string) => scene.unloadSource(n), clearModels: () => scene.clearModels()} as never);
        try {
            await loadModel({sourceName: "procedural:frame", bytes: {from: "url", url: "http://x/a.glb"}, placement: "replaceSource", autoFitOverride: false, translate: true});
            show(scene, "r1");
            setFileBox(NEXT);
            await loadModel({sourceName: "procedural:frame", bytes: {from: "url", url: "http://x/b.glb"}, placement: "replaceSource", autoFitOverride: false, translate: true});
            assert.equal(scene.objects.length, 0, "the earlier result is gone: the new one is not added beside anything");
            show(scene, "r2");
            assert.deepEqual(loads[1].offset, loads[0].offset, "not recentred on the new result's box");
        } finally {
            offViewport();
        }
    } finally {
        down();
    }
});

test("a renderer switch keeps the frame and the models' alignment", async () => {
    const down = nativeUp();
    try {
        // Shown on one viewport: A first (it set the frame), then B beside it; then A unloaded.
        const before = nativeSceneStandIn(FAR);
        await loadModel({sourceName: "a.glb", bytes: {from: "url", url: "http://x/a.glb"}, placement: "overlay"});
        show(before.scene, "a");
        before.setFileBox(NEXT);
        await loadModel({sourceName: "b.glb", bytes: {from: "url", url: "http://x/b.glb"}, placement: "overlay"});
        show(before.scene, "b");
        unloaded("a.glb");
        const shownAt = frame.sceneOffset();
        assert.deepEqual(shownAt, recentred(FAR));
        // The other viewport comes up and loads what was on screen: B alone, first, as a replace.
        const after = nativeSceneStandIn(NEXT);
        const journal = [...loadedModelJournal().entries];
        assert.deepEqual(journal.map((e) => e.sourceName), ["b.glb"]);
        let shown = 0;
        const unsubscribe = useNativeViewport.subscribe((s, p) => {
            if (s.model && s.model !== p.model) show(after.scene, `switch-${++shown}`);
        });
        try {
            await replayModelJournal(journal, () => true);
        } finally {
            unsubscribe();
        }
        assert.deepEqual(after.loads[0].offset, [...shownAt!], "B comes back where it was, not recentred on itself");
        assert.deepEqual(frame.sceneOffset(), shownAt);
        assert.deepEqual(frame.sceneFramePinReasons(), [], "the switch lets the frame go back to its content");
    } finally {
        down();
    }
});

// --- readouts -----------------------------------------------------------------------------------

test("readouts convert through the one frame: a pick, a measurement, on either viewport", () => {
    const {scene} = nativeSceneStandIn(FAR);
    scene.load(new Uint8Array(8), "a");
    loaded("a.glb");
    const corner = [FAR[0], FAR[1], FAR[2]];
    const drawn = frame.modelToScene(corner);
    assert.deepEqual(frame.sceneToModel(drawn), corner, "the scene point maps back to project coordinates");
    // The native viewport's pick readout (NativeViewport: modelPoint(world, scene.sceneOffset)).
    assert.deepEqual(modelPoint(drawn, scene.sceneOffset), corner);
    // A measurement point keeps both.
    const m = measurePoint({world: drawn as [number, number, number], kind: "vertex"} as never);
    assert.deepEqual(m.model, corner);
    // The three.js viewport reads the same store: its mirror is the same offset.
    assert.deepEqual(useModelState.getState().translation?.toArray(), scene.sceneOffset);
});

test("every loader and reader goes through the frame store, none keeps an offset of its own", () => {
    const loader = read("components/viewer/sceneHelpers/setupModelLoader.ts");
    assert.match(loader, /placeInSceneFrame\(/);
    assert.match(loader, /reuse: translate/);
    assert.doesNotMatch(loader, /setTranslation|placeModel\(/);
    const native = read("viewport/native/nativeScene.ts");
    assert.match(native, /placeInSceneFrame\(/);
    assert.doesNotMatch(native, /offsetValid|private offset: Vec3/);
    for (const reader of ["utils/mesh_select/handleClickMesh.ts", "utils/mesh_select/handleClickPoints.ts", "viewport/api/threeViewport.ts", "utils/scene/loadingView.ts", "components/viewer/cellbuilder/sceneContext.ts"]) {
        assert.doesNotMatch(read(reader), /getState\(\)\.translation\b/, `${reader} reads the frame store, not modelState.translation`);
    }
});
