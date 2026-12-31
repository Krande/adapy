// Many stored files as one bulk load, through the load queue and the real loader on the
// three.js-free viewport's stand-in: downloads side by side, each file fetched once, one failure not
// the others' business, and an unticked or cancelled file not put in.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {capabilities} = await import("@/services/capabilities");
const {useModelState} = await import("@/state/modelState");
const {useLoadQueueStore} = await import("@/state/loadQueueStore");
const {useBulkLoadStore} = await import("@/state/bulkLoadStore");
const {cancelOperation} = await import("@/services/operationTracking");
const {useConversionStore} = await import("@/state/conversionStore");
const nativeModel = await import("@/viewport/native/nativeModel");
const {loadTasksFor} = await import("@/components/storage/browser/bulkTargets");
type NativeModel = import("@/viewport/native/nativeModel").NativeModel;

const realFetch = globalThis.fetch;
const files = capabilities.files as unknown as Record<string, unknown>;
const saved = {supports: files.supports, requestDownloadUrl: files.requestDownloadUrl, blobUrl: files.blobUrl, listFiles: files.listFiles};
const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
const names = Array.from({length: 8}, (_, i) => `a/${i}.glb`);
const loadedNames = () => [...useModelState.getState().loadedSourceNames].sort();
const queue = () => useLoadQueueStore.getState();

let fetched: string[] = [];
let running = 0;
let atOnce = 0;
let missing = new Set<string>();
let hold: Promise<void> | null = null;
let close = () => {};

beforeEach(() => {
    [fetched, running, atOnce, missing, hold] = [[], 0, 0, new Set(), null];
    globalThis.fetch = (async (url: string) => {
        const key = decodeURIComponent(new URL(url).pathname.slice(1));
        fetched.push(key);
        atOnce = Math.max(atOnce, ++running);
        await (hold ?? settle(20));
        running--;
        return missing.has(key) ? new Response("", {status: 404, statusText: "Not Found"}) : new Response(new Uint8Array(8));
    }) as typeof fetch;
    files.supports = () => true;
    files.requestDownloadUrl = async () => null;
    files.blobUrl = (_scope: string, key: string) => `http://localhost/${key}`;
    files.listFiles = async () => names.map((key) => ({key, size: 8}));
    useModelState.getState().clearLoadedSources();
    useLoadQueueStore.setState({errors: [], queued: [], current: null});
    const {scene} = nativeSceneStandIn([0, 0, 0, 1, 1, 1]);
    const detach = nativeModel.attachNativeViewport();
    nativeModel.useNativeViewport.setState({state: "active", model: null});
    const take = (model: NativeModel) => {
        scene.load(model.bytes, `native-${model.seq}`, nativeModel.nativeLoadOptions(model, scene.objectCount > 0));
        nativeModel.answerForModel(model);
    };
    const off = nativeModel.useNativeViewport.subscribe((s, p) => {
        if (s.model && s.model !== p.model) setTimeout(take, 0, s.model);
    });
    close = () => (off(), detach());
});
afterEach(() => {
    close();
    globalThis.fetch = realFetch;
    Object.assign(files, saved);
    nativeModel.useNativeViewport.setState({state: "off", model: null});
});

const load = () => {
    for (const t of loadTasksFor(names, "shared", "a")) queue().enqueue(t);
};
const ended = async () => {
    while (queue().current || queue().queued.length) await settle();
};

test("a folder's files are downloaded side by side, each once, and all go in", async () => {
    load();
    await ended();
    assert.deepEqual(loadedNames(), names);
    assert.deepEqual([...fetched].sort(), names, "what was downloaded ahead is what is loaded");
    assert.ok(atOnce > 1, `only ${atOnce} download at a time`);
    assert.deepEqual(queue().errors, []);
    assert.equal(useBulkLoadStore.getState().active, false, "the loading screen is down");
});

test("a file that fails is told by name, and the others go in", async () => {
    missing.add("a/3.glb");
    load();
    await ended();
    assert.deepEqual(loadedNames(), names.filter((n) => n !== "a/3.glb"));
    assert.deepEqual(queue().errors.map((e) => e.name), ["a/3.glb"]);
});

test("a file unticked while the load runs is not put in, and is no error", async () => {
    let go = () => {};
    hold = new Promise((r) => (go = r));
    load();
    while (!fetched.length) await settle();
    queue().removeQueued("a/7.glb");
    go();
    await ended();
    assert.deepEqual(loadedNames(), names.filter((n) => n !== "a/7.glb"));
    assert.deepEqual(queue().errors, []);
});

test("cancelled, the rest is not put in, nothing is an error, and the queue goes on", async () => {
    let go = () => {};
    hold = new Promise((r) => (go = r));
    load();
    while (!fetched.length) await settle();
    const key = Object.keys(useConversionStore.getState().jobs).find((k) => k.startsWith("op:"))!;
    assert.equal(cancelOperation(key), true);
    go();
    await ended();
    assert.deepEqual(loadedNames(), []);
    assert.deepEqual(queue().errors, []);
    hold = null;
    queue().enqueue({name: "a/1.glb"});
    await ended();
    assert.deepEqual(loadedNames(), ["a/1.glb"]);
});

test("what a queued load already brings is not queued again, and a second selection is a load of its own", () => {
    useLoadQueueStore.setState({current: {name: "busy.glb"}, queued: []});
    const [x, y, z, w] = names;
    for (const t of [...loadTasksFor([x, y], "shared"), ...loadTasksFor([z, w], "shared"), ...loadTasksFor([x, z], "shared"), {name: x}]) queue().enqueue(t);
    assert.deepEqual(queue().queued.map((t) => t.bulk?.names), [[x, y], [z, w]]);
    assert.equal(new Set(queue().queued.map((t) => t.name)).size, 2);
    useLoadQueueStore.setState({current: null, queued: []});
});
