// A copy of a streamed result (.sif, .rmed) that a report shares is drawn as an ordinary model under the
// result's name: it is unloaded as one, and the name stops meaning a copy once the result itself is loaded.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

import * as THREE from "three";

await import("../fixtures/panelRealm");
const {loadedModelJournal, modelReplayRunning, onModelsChangedOutsideReplay, recordModelLoad, replayModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {capabilities} = await import("@/services/capabilities");
const {useModelState} = await import("@/state/modelState");
const {getViewerRuntime} = await import("@/state/viewerRuntime");
const {hasNoStoredSource, isLocalSource, isSharedCopy, markLocalSource, noteSharedCopy} = await import("@/utils/groups/localSources");
const {unload_any_source} = await import("@/utils/scene/handlers/unload_any_source");
const {load_fea_streaming} = await import("@/utils/scene/handlers/load_fea_streaming");
const {openFeaSession} = await import("@/utils/scene/fea/streaming/sessionSetup");
const {closeLayerSession} = await import("@/utils/scene/fea/streaming/layerSession");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;

const RESULT = "b.rmed";
const NODES = [[0, 0, 0], [3, 0, 0], [0, 4, 0]];
/** One triangle, as the bake writes a result's mesh. */
function meshGlb(): ArrayBuffer {
    const bin = new Uint8Array(48);
    bin.set(new Uint8Array(new Float32Array(NODES.flat()).buffer), 0);
    bin.set(new Uint8Array(new Uint32Array([0, 1, 2]).buffer), 36);
    const head = JSON.stringify({
        asset: {version: "2.0"}, scene: 0, scenes: [{nodes: [0]}], nodes: [{mesh: 0}],
        meshes: [{primitives: [{attributes: {POSITION: 0}, indices: 1}]}],
        accessors: [
            {bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [3, 4, 0]},
            {bufferView: 1, componentType: 5125, count: 3, type: "SCALAR"},
        ],
        bufferViews: [{buffer: 0, byteOffset: 0, byteLength: 36}, {buffer: 0, byteOffset: 36, byteLength: 12}],
        buffers: [{byteLength: 48}],
    });
    const json = new TextEncoder().encode(head.padEnd(Math.ceil(head.length / 4) * 4));
    const out = new Uint8Array(12 + 8 + json.length + 8 + bin.length);
    const view = new DataView(out.buffer);
    [0x46546c67, 2, out.length, json.length, 0x4e4f534a].forEach((v, i) => view.setUint32(i * 4, v, true));
    out.set(json, 20);
    view.setUint32(20 + json.length, bin.length, true);
    view.setUint32(24 + json.length, 0x004e4942, true);
    out.set(bin, 28 + json.length);
    return out.buffer;
}
const manifest = {version: 2, src: RESULT, fields: [], mesh: {url: "mesh.glb", n_points: 3, n_cells: 1}} as never;
const fetcher = async (url: string) => (url === "mesh.glb" ? meshGlb() : Promise.reject(new Error(`no ${url}`)));

let cleared = 0;
let unloaded: string[] = [];
let off = () => {};
const fea = capabilities.fea as unknown as Record<string, unknown>;
const {supports, fieldFetchers} = fea;
const names = () => [...useModelState.getState().loadedSourceNames];
const load = (...sources: string[]) => sources.forEach((n) => useModelState.getState().registerLoadedSourceName(n));

beforeEach(() => {
    [cleared, unloaded] = [0, []];
    useNativeViewport.setState({state: "active"} as never);
    const layer = new Proxy({vertexCount: 3}, {get: (t, k) => (k in t ? t[k as never] : () => {})});
    const nothing = new Proxy({}, {get: () => () => 0});
    off = setActiveViewport({
        kind: "native",
        clearModels: () => void cleared++,
        unloadSource: (name: string) => void unloaded.push(name),
        selectionCount: () => 0,
        cameraPose: () => ({eye: [0, 0, 5], target: [0, 0, 0], up: [0, 0, 1], fovDeg: 60}),
        modelBounds: () => [0, 0, 0, 0, 0, 0],
        onCameraChange: () => () => {},
        projectToScreen: () => ({width: 1, height: 1}),
        objectVisibility: () => () => "shown",
        overlays: () => nothing,
        billboards: () => ({add: () => 1, update: () => {}, remove: () => {}, clear: () => {}, onClick: () => () => {}, dispose: () => {}}),
        results: {createResultMesh: () => layer},
    } as unknown as ViewportApi);
    Object.assign(fea, {supports: () => true, fieldFetchers: () => ({cacheKey: "k", fetcher, rangeFetcher: fetcher})});
});
afterEach(() => {
    closeLayerSession();
    off();
    Object.assign(fea, {supports, fieldFetchers});
    useNativeViewport.setState({state: "off", model: null} as never);
    noteSharedCopy(RESULT, false);
    getViewerRuntime().scene.current = null;
    useModelState.getState().clearLoadedSources();
});

test("a copy of a result is unloaded alone; the result itself still takes the scene with it", async () => {
    load("a.glb", RESULT);
    noteSharedCopy(RESULT, true);
    await unload_any_source(RESULT);
    assert.deepEqual([names(), cleared, unloaded], [["a.glb"], 0, [RESULT]]);
    noteSharedCopy(RESULT, false);
    load(RESULT);
    await unload_any_source(RESULT);
    assert.deepEqual([names(), cleared], [[], 1]);
});

const MARKS: [string, () => void][] = [
    ["a copy", () => noteSharedCopy(RESULT, true)],
    ["a file from disk", () => markLocalSource(RESULT, 5)],
];
for (const [what, mark] of MARKS) {
    test(`a stored result loaded on result layers under the name of ${what} is a stored file, and the only model`, async () => {
        load("a.glb", RESULT);
        mark();
        recordModelLoad({sourceName: RESULT, bytes: {from: "url", url: "blob:x"}});
        await load_fea_streaming({sourceName: RESULT, manifest, fieldName: null, stepIndex: 0} as never);
        assert.deepEqual([hasNoStoredSource(RESULT), names()], [false, [RESULT]]);
        // (what a switch of the renderer loads again)
        assert.equal(loadedModelJournal().entries.length, 0);
    });

    test(`a stored result loaded into the three.js scene under the name of ${what} is a stored file`, async () => {
        useNativeViewport.setState({state: "off"} as never);
        getViewerRuntime().scene.current = new THREE.Scene();
        load(RESULT);
        mark();
        // Whoever follows the loaded models asks as they change.
        let then: boolean | null = null;
        const stop = useModelState.subscribe((s) => void (s.loadedSourceNames.has(RESULT) && (then = isSharedCopy(RESULT) || isLocalSource(RESULT))));
        // (as far as the names go: the canvas is gone before the mesh is built)
        const gone = async (url: string) => ((getViewerRuntime().scene.current = null), fetcher(url));
        await assert.rejects(openFeaSession({fetcher: gone as never, sourceName: RESULT, manifest, stage: () => {}, throwIfAborted: () => {}}), /scene not ready/);
        stop();
        assert.deepEqual([hasNoStoredSource(RESULT), then, names()], [false, false, [RESULT]]);
    });
}

test("a result under the name of a copy that a switch of the renderer has brought back: no model still to come joins it", async () => {
    const {fetch} = globalThis;
    const waiting = new Map<string, () => void>();
    globalThis.fetch = (async (url: string) => {
        await new Promise<void>((r) => waiting.set(url, r));
        return new Response(new Uint8Array([1]));
    }) as never;
    const asked = async (url: string) => {
        for (const end = Date.now() + 10_000; !waiting.has(url); await new Promise((r) => setTimeout(r, 5))) assert.ok(Date.now() < end, `${url} is asked for`);
    };
    let outside = 0;
    const stop = onModelsChangedOutsideReplay(() => outside++);
    try {
        for (const [i, sourceName] of [RESULT, "b.glb"].entries()) {
            recordModelLoad({sourceName, bytes: {from: "url", url: sourceName}, placement: i ? "overlay" : "replace", sharedCopy: !i});
            load(sourceName);
        }
        const replay = replayModelJournal([...loadedModelJournal().entries], () => true);
        await asked(RESULT);
        waiting.get(RESULT)!();
        await asked("b.glb");
        outside = 0;
        await load_fea_streaming({sourceName: RESULT, manifest, fieldName: null, stepIndex: 0} as never);
        assert.equal(modelReplayRunning(), false);
        assert.ok(outside > 0, "it is the user's doing: a measurement of both views stops");
        waiting.get("b.glb")!();
        await replay;
        await new Promise((r) => setTimeout(r, 20));
        assert.deepEqual([names(), loadedModelJournal().entries.length], [[RESULT], 0]);
    } finally {
        stop();
        globalThis.fetch = fetch;
    }
});
