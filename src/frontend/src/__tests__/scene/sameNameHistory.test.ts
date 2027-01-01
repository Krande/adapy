// A file from disk, or a shared copy, that takes the place of the stored model of its name while that name stays
// listed: the steps this makes and what undoing them shows, on both viewports. The loads, the unloading and the
// history are the real ones; only the download, the model worker and the WebGPU renderer are stood in for.
import assert from "node:assert/strict";
import {register} from "node:module";
import {afterEach, beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
const WORKER = `export default class {
  listeners = [];
  addEventListener(_, l) { this.listeners.push(l); }
  removeEventListener(_, l) { this.listeners = this.listeners.filter((o) => o !== l); }
  terminate() {}
  postMessage({id, path, argumentList}) {
    const key = argumentList?.[0]?.value;
    const value = path?.[0] === "buildHierarchy" ? {id: key, name: key, children: []} : undefined;
    Promise.resolve().then(() => [...this.listeners].forEach((l) => l({data: {id, type: "RAW", value}})));
  }
}`;
register("data:text/javascript," + encodeURIComponent(`export async function load(url, context, next) {
  if (/\\?worker/.test(url)) return {format: "module", source: ${JSON.stringify(WORKER)}, shortCircuit: true};
  return next(url, context);
}`));

const THREE = await import("three");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {capabilities} = await import("@/services/capabilities");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {loadedSourceGroups, useModelState} = await import("@/state/modelState");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {useSelectedObjectStore} = await import("@/state/useSelectedObjectStore");
const {useTreeViewStore} = await import("@/state/treeViewStore");
const {useViewerHistoryStore} = await import("@/state/viewerHistoryStore");
const {getViewerRuntime} = await import("@/state/viewerRuntime");
const {installViewportPanelBridge} = await import("@/components/viewer/sceneHelpers/viewportPanelBridge");
const {loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
const {clearModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {markLocalSource} = await import("@/utils/groups/localSources");
const {CustomBatchedMesh} = await import("@/utils/mesh_select/CustomBatchedMesh");
const {clearScene} = await import("@/utils/scene/handlers/clear_scene");
const {startSceneRecording} = await import("@/utils/scene/sceneRestore");
const {bindViewerHistoryReset} = await import("@/utils/scene/viewerHistoryBindings");
const {gpuMeshPicker} = await import("@/utils/mesh_select/GpuMeshPicker");
// (the three.js view's click geometry is built by a worker too, and nothing is clicked here)
(Object.getPrototypeOf(gpuMeshPicker) as unknown as {_doRegisterMesh: () => Promise<void>})._doRegisterMesh = async () => {};
const {createThreeViewport} = await import("@/viewport/api/threeViewport");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const nativeModel = await import("@/viewport/native/nativeModel");
const {createNativeViewportApi} = await import("@/viewport/native/nativeViewportApi");
const {announceNativeModel} = await import("@/viewport/native/announceNativeModel");
const {bindNativeHistory} = await import("@/viewport/native/nativeViewportHistory");
type Kind = "native" | "three";
type Opened = "disk" | "copy";

const A = "a.glb";

/** One triangle, the one element "0" of its file. */
function glb(): Uint8Array {
    const bin = new Uint8Array(48);
    bin.set(new Uint8Array(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]).buffer), 0);
    bin.set(new Uint8Array(new Uint32Array([0, 1, 2]).buffer), 36);
    const json = JSON.stringify({
        asset: {version: "2.0"}, scene: 0, nodes: [{name: "node0", mesh: 0}],
        scenes: [{nodes: [0], extras: {id_hierarchy: {"0": ["part", "*"]}, draw_ranges_node0: {"0": [0, 3]}}}],
        meshes: [{primitives: [{attributes: {POSITION: 0}, indices: 1}]}],
        accessors: [
            {bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [1, 1, 0]},
            {bufferView: 1, componentType: 5125, count: 3, type: "SCALAR"},
        ],
        bufferViews: [{buffer: 0, byteLength: 36}, {buffer: 0, byteOffset: 36, byteLength: 12}], buffers: [{byteLength: 48}],
    });
    const text = new TextEncoder().encode(json.padEnd(Math.ceil(json.length / 4) * 4));
    const out = new Uint8Array(28 + text.length + bin.length), view = new DataView(out.buffer);
    [0x46546c67, 2, out.length, text.length, 0x4e4f534a].forEach((n, i) => view.setUint32(i * 4, n, true));
    out.set(text, 20);
    [bin.length, 0x004e4942].forEach((n, i) => view.setUint32(20 + text.length + i * 4, n, true));
    out.set(bin, 28 + text.length);
    return out;
}

const hist = () => useViewerHistoryStore.getState();
const steps = () => hist().past.map((e) => e.label);
const listed = () => [...useModelState.getState().loadedSourceNames].sort();
const rows = () => (useTreeViewStore.getState().treeData?.children ?? []).map((r) => r.source_name);
const turn = (ms = 5) => new Promise((r) => setTimeout(r, ms));

/** The view on screen: how many models of a name it draws, and whether the last of them is hidden. */
interface View {
    drawn: (name: string) => number;
    hidden: (name: string) => boolean;
    hide: (name: string) => void;
    close: () => void;
}

function nativeView(): View {
    const {scene} = nativeSceneStandIn([0, 0, 0, 1, 1, 1]);
    const api = createNativeViewportApi(scene);
    const detach = nativeModel.attachNativeViewport();
    const ends = [setActiveViewport(api), bindNativeHistory(scene), detach];
    // As NativeViewport takes a model it is handed.
    ends.push(nativeModel.useNativeViewport.subscribe(({model}, before) => {
        if (!model || model === before.model) return;
        setTimeout(() => {
            const add = model.placement === "overlay" && scene.objectCount > 0;
            scene.load(model.bytes, `native-${model.seq}`, nativeModel.nativeLoadOptions(model, add));
            announceNativeModel(scene, model, `native-${model.seq}`, add);
            nativeModel.answerForModel(model);
        }, 0);
    }));
    const keys = (name: string) => [...scene.modelSources()].filter(([, source]) => source === name).map(([key]) => key);
    const ref = (name: string) => ({model: keys(name).at(-1)!, id: "a"});
    nativeModel.useNativeViewport.setState({state: "active", model: null});
    return {
        drawn: (name) => keys(name).length,
        hidden: (name) => api.objectVisibility()(ref(name).model, "a") === "hidden",
        hide: (name) => void api.hide([ref(name)]),
        close: () => ends.forEach((end) => end()),
    };
}

function threeView(): View {
    const scene = new THREE.Scene();
    getViewerRuntime().scene.current = scene;
    nativeModel.useNativeViewport.setState({state: "off", model: null});
    const withdraw = setActiveViewport(createThreeViewport({} as never));
    /** The models drawn, in the order they came. */
    const meshes = () => {
        const out: InstanceType<typeof CustomBatchedMesh>[] = [];
        scene.traverse((o) => void (o instanceof CustomBatchedMesh && out.push(o)));
        return out;
    };
    const groupOf = (name: string) => loadedSourceGroups.get(name);
    const meshOf = (name: string) => meshes().find((m) => {
        for (let o: InstanceType<typeof THREE.Object3D> | null = m; o; o = o.parent) if (o === groupOf(name)) return true;
        return false;
    })!;
    return {
        // (every model here is called a.glb or other.glb, and another.glb is listed when it is drawn)
        drawn: (name) => meshes().length - listed().filter((n) => n !== name).length,
        hidden: (name) => meshOf(name).getHiddenRanges().size > 0,
        hide: (name) => meshOf(name).hideBatchDrawRange(["0"] as never),
        close: () => (withdraw(), void (getViewerRuntime().scene.current = null)),
    };
}

const files = capabilities.files as unknown as Record<string, unknown>;
const saved = {supports: files.supports, requestDownloadUrl: files.requestDownloadUrl, blobUrl: files.blobUrl};
const realFetch = globalThis.fetch;
/** Every file is the one triangle, without the progress events a browser has for a body that is read. */
const answers = (async () => Object.defineProperty(new Response(glb() as BodyInit), "body", {value: undefined})) as unknown as typeof fetch;
installViewportPanelBridge();
startSceneRecording();
let view: View;
let unbind = () => {};

async function stored(name = A): Promise<void> {
    useLoadQueueStore.getState().enqueue({name});
    await turn();
    while (useLoadQueueStore.getState().current) await turn();
    await turn(20);
}
async function open(what: Opened, placement: "replace" | "overlay"): Promise<void> {
    if (what === "disk") markLocalSource(A, 8, {name: A} as File);
    await loadModel({sourceName: A, bytes: {from: "bytes", bytes: glb()}, placement, sharedCopy: what === "copy"});
    await turn(20);
}
async function go(direction: "undo" | "redo"): Promise<void> {
    hist()[direction]();
    while (hist().pending) await hist().pending;
    await turn(20);
}

beforeEach(async () => {
    globalThis.fetch = answers;
    files.supports = () => true;
    files.requestDownloadUrl = async () => null;
    files.blobUrl = (_scope: string, key: string) => `http://localhost/${key}`;
    useLoadQueueStore.setState({errors: []});
    useNoticeToastStore.getState().dismiss();
});
afterEach(async () => {
    await clearScene();
    unbind();
    view.close();
    clearModelJournal();
    useSelectedObjectStore.getState().clearSelectedObjects();
    nativeModel.useNativeViewport.setState({state: "off", model: null});
    globalThis.fetch = realFetch;
    Object.assign(files, saved);
});
function start(kind: Kind): void {
    view = kind === "native" ? nativeView() : threeView();
    unbind = bindViewerHistoryReset();
    hist().reset();
}

for (const kind of ["native", "three"] as const) {
    for (const placement of ["replace", "overlay"] as const) {
        test(`${kind}, ${placement}: a file from disk in place of the stored one is its own step, and an undo brings the stored one back as it was`, async () => {
            start(kind);
            await stored();
            view.hide(A);
            hist().reset();
            await open("disk", placement);
            assert.deepEqual(steps(), ["remove a.glb", "load a.glb"]);
            assert.deepEqual([listed(), view.drawn(A), view.hidden(A), rows()], [[A], 1, false, [A]], "the new one alone");

            await go("undo");
            assert.deepEqual([listed(), view.drawn(A), rows()], [[], 0, []]);
            await go("undo");
            // (the three.js view empties its scene for a replace before anyone is told: nothing to read by then)
            const kept = kind === "native" || placement === "overlay";
            assert.deepEqual([listed(), view.drawn(A), view.hidden(A), rows()], [[A], 1, kept, [A]]);
            assert.deepEqual([steps(), hist().future.length], [[], 2]);

            await go("redo");
            assert.deepEqual([listed(), view.drawn(A)], [[], 0]);
            await go("redo");
            assert.deepEqual(listed(), []);
            assert.match(useNoticeToastStore.getState().message!, /^a\.glb was opened from your computer and cannot be loaded again/);
        });

        test(`${kind}, ${placement}: a shared copy in place of the stored one leaves the step that brings that back`, async () => {
            start(kind);
            await stored();
            hist().reset();
            await open("copy", placement);
            assert.deepEqual([steps(), view.drawn(A), rows()], [["remove a.glb"], 1, [A]]);
            await go("undo");
            assert.match(useNoticeToastStore.getState().message!, /Another model named a\.glb is open: remove it first\./);
            const {unload_any_source} = await import("@/utils/scene/handlers/unload_any_source");
            await unload_any_source(A);
            assert.deepEqual([steps(), view.drawn(A)], [["remove a.glb"], 0], "its removal is no step");
            await go("undo");
            assert.deepEqual([listed(), view.drawn(A), steps()], [[A], 1, []]);
        });
    }

    test(`${kind}: a replace with others open is one removal and one load`, async () => {
        start(kind);
        await stored("other.glb");
        await stored();
        hist().reset();
        await open("disk", "replace");
        assert.deepEqual(steps(), ["remove 2 models", "load a.glb"]);
        await go("undo");
        await go("undo");
        assert.deepEqual([listed(), view.drawn(A), view.drawn("other.glb")], [[A, "other.glb"], 1, 1]);
    });

    test(`${kind}: the stored file loaded again under its name is no step`, async () => {
        start(kind);
        await stored();
        assert.deepEqual(steps(), ["load a.glb"]);
        await stored();
        assert.deepEqual(steps(), ["load a.glb"]);
    });

    test(`${kind}: a file from disk that can't be read takes no place`, async (t) => {
        t.mock.method(console, "warn", () => {});
        start(kind);
        await stored();
        const unmark = markLocalSource(A, 8);
        globalThis.fetch = (async () => { throw new Error("offline"); }) as typeof fetch;
        await assert.rejects(loadModel({sourceName: A, bytes: {from: "url", url: "http://localhost/gone"}, placement: "overlay"}));
        unmark();
        await turn(20);
        assert.deepEqual([steps(), listed(), view.drawn(A)], [["load a.glb"], [A], 1]);
    });

    test(`${kind}: a second file from disk of one name is a step of its own, and the first can't come back`, async () => {
        start(kind);
        await open("disk", "replace");
        await open("disk", "overlay");
        assert.deepEqual([steps(), view.drawn(A)], [["load a.glb", "load a.glb"], 1]);
        await go("undo");
        assert.deepEqual([listed(), view.drawn(A)], [[], 0]);
    });
}
