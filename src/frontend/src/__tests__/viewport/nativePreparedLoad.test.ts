// A model prepared for the renderer in a worker (viewport/native/glbPrepare.ts) goes into the
// three.js-free viewport's scene without the file being read on the main thread: no `loadGlb`, no
// `glbBounds`, one `loadPreparedGlb`. And only when it was prepared for exactly the placement the
// load has now: anything else is read from the file, as before. Counted over a stand-in renderer.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {join} from "node:path";
import {test} from "node:test";

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {resetSceneFrame, sceneOffset, useSceneFrameStore, pinSceneFrame} = await import("@/state/sceneFrameStore");
const {FEATURE_EDGE_ANGLE_DEG, glbReadOptions, nativeFeatureEdgeAngle} = await import("@/viewport/native/glbPrepare");
type PreparedGlb = import("@/viewport/native/glbPrepare").PreparedGlb;

// Far from the origin, so the frame the first model establishes is not the zero offset.
const FIRST = [1000, 2000, 30, 1010, 2010, 33];
const boxOf = (i: number) => [1000 + 20 * i, 2000, 30, 1010 + 20 * i, 2010, 33];
const bytes = new Uint8Array(8);
const MODELS = 12;

type Stand = ReturnType<typeof nativeSceneStandIn>;

/** `stand`'s next file as a worker prepared it for the frame on screen. */
function preparedNow(stand: Stand, change: Partial<PreparedGlb> = {}): PreparedGlb {
    const o = sceneOffset()!;
    const offset: [number, number, number] = [o[0], o[1], o[2]];
    return {blob: stand.prepared(change.offset ?? offset), offset, featureEdgeAngleDeg: nativeFeatureEdgeAngle(), ...change};
}

/** A bulk load of MODELS models: the first read from its file, the rest prepared when `ahead`. */
function bulkLoad(ahead: boolean, options: Parameters<typeof nativeSceneStandIn>[1] = {}) {
    resetSceneFrame();
    const stand = nativeSceneStandIn(FIRST, options);
    for (let i = 0; i < MODELS; i++) {
        stand.setFileBox(boxOf(i));
        const prepared = ahead && i > 0 ? preparedNow(stand) : null;
        stand.scene.load(bytes, `m${i}`, {add: i > 0, sourceName: `source ${i}`, prepared});
    }
    return stand;
}

const count = (stand: Stand, name: string) => stand.calls[name] ?? 0;

test("models prepared ahead are uploaded, not read: no loadGlb and no glbBounds after the first", () => {
    const stand = bulkLoad(true);
    assert.equal(count(stand, "loadPreparedGlb"), MODELS - 1, "every model after the first is uploaded from its prepared blob");
    assert.equal(count(stand, "loadGlb"), 1, "only the first model, which establishes the frame, is read on the main thread");
    assert.equal(count(stand, "glbBounds"), 1, "a prepared model's file is not parsed for its box either");
    assert.equal(stand.scene.objectCount, MODELS);
});

test("a bulk load of prepared models gives the scene a direct one gives", () => {
    const direct = bulkLoad(false);
    const directFrame = sceneOffset();
    const directScene = {ids: direct.scene.objects.map((o) => o.id), bounds: direct.scene.modelBounds};
    const ahead = bulkLoad(true);
    assert.equal(count(direct, "loadPreparedGlb"), 0);
    assert.deepEqual(sceneOffset(), directFrame);
    assert.deepEqual(ahead.loads.map((l) => l.offset), direct.loads.map((l) => l.offset), "every model at the offset a direct load places it at");
    assert.deepEqual({ids: ahead.scene.objects.map((o) => o.id), bounds: ahead.scene.modelBounds}, directScene);
    assert.equal(useSceneFrameStore.getState().hasContent, true);
});

test("a model prepared for another offset than the frame's is read from its file", () => {
    resetSceneFrame();
    const stand = nativeSceneStandIn(FIRST);
    stand.scene.load(bytes, "m0", {sourceName: "source 0"});
    const frame = [...sceneOffset()!];
    stand.setFileBox(boxOf(1));
    stand.scene.load(bytes, "m1", {add: true, prepared: preparedNow(stand, {offset: [frame[0] + 1, frame[1], frame[2]]})});
    assert.equal(count(stand, "loadPreparedGlb"), 0, "a blob with another offset baked in was uploaded");
    assert.equal(count(stand, "loadGlb"), 2);
    assert.deepEqual(stand.loads[1].offset, frame, "the model is where the frame puts it");
    assert.equal(stand.scene.objectCount, 2);
});

test("a prepared model is not taken by a load that establishes the frame", () => {
    resetSceneFrame();
    const stand = nativeSceneStandIn(FIRST);
    stand.scene.load(bytes, "m0", {});
    const stale = preparedNow(stand);
    // A replace starts afresh: the frame is this model's own, whatever was there.
    stand.setFileBox([50, 60, 0, 60, 70, 3]);
    stand.scene.load(bytes, "m1", {prepared: stale});
    assert.equal(count(stand, "loadPreparedGlb"), 0);
    assert.equal(count(stand, "loadGlb"), 2);
    assert.equal(count(stand, "glbBounds"), 2, "the replacing model's own box places it");
    assert.notDeepEqual(stand.loads[1].offset, stale.offset);
});

test("the first model of an empty scene is uploaded from its blob when the frame is pinned for it", () => {
    resetSceneFrame();
    const release = pinSceneFrame("loading view", {offset: [-1005, -2005, -30], untilContent: true});
    try {
        const stand = nativeSceneStandIn(FIRST);
        stand.scene.load(bytes, "m0", {prepared: preparedNow(stand)});
        assert.equal(count(stand, "loadPreparedGlb"), 1);
        assert.equal(count(stand, "loadGlb"), 0);
        assert.equal(count(stand, "glbBounds"), 0);
        assert.deepEqual(stand.loads[0].offset, [-1005, -2005, -30]);
        const frame = useSceneFrameStore.getState();
        assert.equal(frame.hasContent, true, "the frame has content, as after a direct load");
        assert.equal(frame.pins.size, 0, "the pin that waited for the first content is done");
    } finally {
        release();
    }
});

test("a model prepared with another feature-edge angle is read from its file", () => {
    resetSceneFrame();
    const stand = nativeSceneStandIn(FIRST);
    stand.scene.load(bytes, "m0", {});
    stand.scene.load(bytes, "m1", {add: true, prepared: preparedNow(stand, {featureEdgeAngleDeg: nativeFeatureEdgeAngle() === 0 ? FEATURE_EDGE_ANGLE_DEG : 0})});
    assert.equal(count(stand, "loadPreparedGlb"), 0);
    assert.equal(count(stand, "loadGlb"), 2);
    // The load's own angle decides, when it names one.
    stand.scene.load(bytes, "m2", {add: true, featureEdgeAngleDeg: 12, prepared: preparedNow(stand)});
    assert.equal(count(stand, "loadPreparedGlb"), 0);
    stand.scene.load(bytes, "m3", {add: true, featureEdgeAngleDeg: 12, prepared: preparedNow(stand, {featureEdgeAngleDeg: 12})});
    assert.equal(count(stand, "loadPreparedGlb"), 1);
});

test("a blob the renderer refuses falls back to the file, and the model is in the scene", () => {
    resetSceneFrame();
    const stand = nativeSceneStandIn(FIRST);
    stand.scene.load(bytes, "m0", {});
    const warn = console.warn;
    const warned: unknown[][] = [];
    console.warn = (...args: unknown[]) => void warned.push(args);
    try {
        stand.scene.load(bytes, "m1", {add: true, prepared: {...preparedNow(stand), blob: new Uint8Array(64)}});
    } finally {
        console.warn = warn;
    }
    assert.equal(count(stand, "loadPreparedGlb"), 1, "the blob was offered");
    assert.equal(count(stand, "loadGlb"), 2, "and the file read when it was refused");
    assert.equal(stand.scene.objectCount, 2);
    assert.equal(warned.length, 1);
    assert.deepEqual(stand.loads[1].offset, [...sceneOffset()!]);
});

test("a renderer module older than prepared loads reads every file, without a word", () => {
    const warn = console.warn;
    let warned = 0;
    console.warn = () => void warned++;
    let stand: Stand;
    try {
        stand = bulkLoad(true, {preparedLoads: false});
    } finally {
        console.warn = warn;
    }
    assert.equal(count(stand, "loadGlb"), MODELS);
    assert.equal(count(stand, "loadPreparedGlb"), 0);
    assert.equal(stand.scene.objectCount, MODELS);
    assert.equal(warned, 0, "an older module is not a failure to report per model");
});

test("a file read on the main thread is read with the options a worker prepares it with", () => {
    resetSceneFrame();
    const stand = nativeSceneStandIn(FIRST);
    stand.scene.load(bytes, "m0", {});
    const offset = [...sceneOffset()!] as [number, number, number];
    const {effects: _effects, ...read} = stand.loads[0] as Record<string, unknown>;
    assert.deepEqual(read, glbReadOptions(nativeFeatureEdgeAngle(), offset, false), "loadGlb and prepareGlb must be given the same options, or a prepared model is another model");
});

test("the viewport hands the scene the blob that came with the model, and the bulk load prepares and lets go", () => {
    const viewport = readFileSync(join(process.cwd(), "src/viewport/native/NativeViewport.tsx"), "utf8");
    assert.match(viewport, /scene\.load\(model\.bytes, key, \{[^}]*prepared: model\.takePrepared\?\.\(\)[^}]*\}\)/);
    // runBulkLoad.ts pulls in the stores and the scene: its wiring is read, not run.
    const loads = readFileSync(join(process.cwd(), "src/components/asset_browser/assetsTab/runBulkLoad.ts"), "utf8");
    const bulk = loads.slice(loads.indexOf("async function runBulkLoad<"));
    assert.match(bulk, /const endPreparing = beginGlbPreparing\(\)/);
    assert.match(bulk, /preparedAhead<[^>]*>\(\s*downloadedAhead</, "a model is prepared after it is downloaded, as part of preparing its node");
    assert.match(bulk, /await prepareGlbAhead\(p\.url, glb, /);
    assert.match(bulk, /finally \{[\s\S]*dropPreparedGlbs\(ahead\);[\s\S]*endPreparing\(\);/, "the workers end with the bulk load, cancelled or not");
});
