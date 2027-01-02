// A model the three.js-free viewport cannot show: the load that handed it over fails, so its error is
// shown where failed loads are, and the source is not listed as loaded.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {capabilities} = await import("@/services/capabilities");
const {useModelState} = await import("@/state/modelState");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const nativeModel = await import("@/viewport/native/nativeModel");
const {nativeLoadOptions, useNativeViewport} = nativeModel;
const {loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
const {clearModelJournal, loadedModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
type NativeModel = import("@/viewport/native/nativeModel").NativeModel;

const BOX = [0, 0, 0, 1, 1, 1];
const realFetch = globalThis.fetch;
const files = capabilities.files as unknown as Record<string, unknown>;
const saved = {supports: files.supports, requestDownloadUrl: files.requestDownloadUrl, blobUrl: files.blobUrl};
const settle = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));
const from = (name: string) => ({sourceName: name, bytes: {from: "url" as const, url: `http://localhost/${name}`}, placement: "overlay" as const});
const loadedNames = () => [...useModelState.getState().loadedSourceNames];

/** A viewport that answers for its models as NativeViewport does, over the stand-in scene; `refuse`
 *  names the files its renderer cannot read. */
function viewport(refuse: string[]) {
    const {scene} = nativeSceneStandIn(BOX);
    const shown: string[] = [];
    const detach = nativeModel.attachNativeViewport?.() ?? (() => {});
    const take = (model: NativeModel) => {
        if (refuse.includes(model.sourceName)) return nativeModel.answerForModel?.(model, new Error("cannot read this file"));
        scene.load(model.bytes, `native-${model.seq}`, nativeLoadOptions(model, scene.objectCount > 0));
        shown.push(model.sourceName);
        nativeModel.answerForModel?.(model);
    };
    // Later, as an effect runs after the state it follows.
    const off = useNativeViewport.subscribe((s, p) => {
        if (s.model && s.model !== p.model) setTimeout(take, 0, s.model);
    });
    return {shown, close: () => (off(), detach())};
}

beforeEach(() => {
    globalThis.fetch = (async () => new Response(new Uint8Array(8))) as typeof fetch;
    files.supports = () => true;
    files.requestDownloadUrl = async () => null;
    files.blobUrl = (_scope: string, key: string) => `http://localhost/${key}`;
    useModelState.getState().clearLoadedSources();
    clearModelJournal();
    useLoadQueueStore.setState({errors: []});
    useNativeViewport.setState({state: "active", model: null});
});
afterEach(() => {
    globalThis.fetch = realFetch;
    Object.assign(files, saved);
    useNativeViewport.setState({state: "off", model: null});
});

test("a file the viewport cannot read is an error in the activity toast, and not listed as loaded", async () => {
    const v = viewport(["bad.glb"]);
    try {
        useLoadQueueStore.getState().enqueue({name: "good.glb"});
        useLoadQueueStore.getState().enqueue({name: "bad.glb"});
        while (useLoadQueueStore.getState().current) await settle(5);
        assert.deepEqual(useLoadQueueStore.getState().errors, [{name: "bad.glb", message: "cannot read this file"}]);
        assert.deepEqual(loadedNames(), ["good.glb"]);
        assert.deepEqual(loadedModelJournal().entries.map((e) => e.sourceName), ["good.glb"], "nor loaded again after a renderer switch");
    } finally {
        v.close();
    }
});

test("loads made at once are each shown, none taking another's place", async () => {
    const v = viewport([]);
    try {
        await Promise.all(["a.glb", "b.glb", "c.glb"].map((n) => loadModel(from(n))));
        assert.deepEqual(v.shown.sort(), ["a.glb", "b.glb", "c.glb"]);
        assert.deepEqual(loadedNames().sort(), ["a.glb", "b.glb", "c.glb"]);
    } finally {
        v.close();
    }
});

test("a viewport that fails with a model on its hands leaves it listed, for the one that takes over", async () => {
    const detach = nativeModel.attachNativeViewport();
    const load = loadModel(from("a.glb"));
    await settle();
    assert.deepEqual(loadedNames(), [], "not listed before it is shown");
    useNativeViewport.setState({state: "failed", error: "device lost"});
    await load;
    assert.deepEqual(loadedNames(), ["a.glb"]);
    assert.deepEqual(loadedModelJournal().entries.map((e) => e.sourceName), ["a.glb"]);
    detach();
});

test("a viewport closed with a model on its hands ends the load instead of leaving it waiting", async () => {
    const detach = nativeModel.attachNativeViewport();
    const load = loadModel(from("a.glb"));
    const failed = assert.rejects(load, /closed before the model was shown/);
    await settle();
    detach();
    await failed;
    assert.deepEqual(loadedNames(), []);
});

test("a scene whose load failed after it was cleared tells everyone its objects are gone", () => {
    const {scene} = nativeSceneStandIn(BOX);
    scene.load(new Uint8Array(8), "a");
    assert.equal(scene.objectCount, 1);
    let told = 0;
    let changed = 0;
    scene.onLoaded.add(() => void told++);
    scene.onChange = () => void changed++;
    const own = scene as unknown as {renderer: object};
    const reading = own.renderer;
    own.renderer = new Proxy(reading, {
        get: (target, name) => (name === "loadGlb" ? () => { throw new Error("cannot read this file"); } : Reflect.get(target, name)),
    });
    assert.throws(() => scene.load(new Uint8Array(8), "b"), /cannot read this file/);
    assert.equal(scene.objectCount, 0);
    assert.equal(scene.objects.length, 0);
    assert.ok(told > 0 && changed > 0);
});

test("a file from disk or a shared copy that takes a stored file's name is not described as that file", async () => {
    const {describeLoadedModel, describeStoredModel, startSceneRecording} = await import("@/utils/scene/sceneRestore");
    const {markLocalSource, shownSource, STORED_SOURCE} = await import("@/utils/groups/localSources");
    startSceneRecording();
    const v = viewport([]);
    const stored = async () => {
        useLoadQueueStore.getState().enqueue({name: "a.glb"});
        while (useLoadQueueStore.getState().current) await settle(5);
        await settle(5);
    };
    try {
        await stored();
        assert.ok(describeLoadedModel("a.glb"), "a stored file can be loaded again");
        markLocalSource("a.glb", 8);
        assert.equal(shownSource("a.glb"), STORED_SOURCE, "still on screen while the file from disk loads");
        await loadModel({...from("a.glb"), bytes: {from: "bytes", bytes: new Uint8Array(8)}});
        assert.equal(describeLoadedModel("a.glb"), null);
        await loadModel({...from("a.glb"), sharedCopy: true});
        assert.equal(describeLoadedModel("a.glb"), null);
        assert.ok(describeStoredModel("a.glb"), "the stored one is still known");
        useModelState.getState().unregisterLoadedSource("a.glb");
        await stored();
        assert.equal(shownSource("a.glb"), STORED_SOURCE);
        assert.ok(describeLoadedModel("a.glb"));
    } finally {
        v.close();
    }
});
