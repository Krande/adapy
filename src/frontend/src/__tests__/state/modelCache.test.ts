// The model cache (state/model_worker): the tree and ranges of each loaded model, which picking reads.
// They are there whatever the browser's storage does, and go when the model does -- on this page, and
// what an earlier visit left behind.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

await import("../fixtures/panelRealm");
// Comlink.expose() listens on the worker's own scope as the module is imported.
(globalThis as Record<string, unknown>).addEventListener ??= () => {};
const {ModelWorkerAPI} = await import("@/state/model_worker/modelCache.worker");
const {useTreeViewStore} = await import("@/state/treeViewStore");
type TreeNodeData = import("@/components/tree_view/CustomNode").TreeNodeData;
type ModelData = import("@/state/model_worker/modelCache.worker").ModelData;

const HIERARCHY: Record<string, [string, string | number]> = {"0": ["root", "*"], "1": ["part", 0]};
const RANGES = {node0: {1: [0, 30] as [number, number]}};
const FACES = {node0: {1: [[0, 30, 7, 0] as [number, number, number, number]]}};
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

test("a model is picked although the browser stores nothing", async () => {
    // Node has no IndexedDB: every write is refused.
    const cache = new ModelWorkerAPI();
    await cache.add("m", HIERARCHY, RANGES, FACES);
    assert.deepEqual(await cache.getDrawRange("m", "node0", 4), ["1", 0, 30]);
    assert.equal(await cache.getNameFromRangeId("m", "1"), "part");
});

test("a removed model is gone from memory too", async () => {
    const cache = new ModelWorkerAPI();
    await cache.add("m", HIERARCHY, RANGES, FACES).catch(() => {});
    assert.equal(await cache.hasFaceRanges("m"), true);
    await cache.remove("m").catch(() => {});
    assert.equal(await cache.getDrawRange("m", "node0", 4), null);
    assert.equal(await cache.getNameFromRangeId("m", "1"), null);
    assert.equal(await cache.hasFaceRanges("m"), false);
});

test("a model read again without face regions has none", async () => {
    const cache = new ModelWorkerAPI();
    await cache.add("m", HIERARCHY, RANGES, FACES).catch(() => {});
    assert.equal(await cache.hasFaceRanges("m"), true);
    await cache.add("m", HIERARCHY, RANGES).catch(() => {});
    assert.equal(await cache.hasFaceRanges("m"), false);
});

// --- the entries in IndexedDB, over a table and locks two pages share -----------------------------

function browser() {
    const stored = new Map<string, ModelData>();
    const held = new Map<string, () => void>();
    const table = {
        get: async (key: string) => stored.get(key),
        put: async (entry: ModelData) => void stored.set(entry.key, entry),
        delete: async (key: string) => void stored.delete(key),
        bulkDelete: async (keys: string[]) => keys.forEach((k) => stored.delete(k)),
        keys: async () => [...stored.keys()],
    };
    const locks = {
        request: (name: string, callback: () => Promise<unknown>) =>
            new Promise<void>((resolve) => {
                held.set(name, resolve);
                void callback();
            }),
        query: async () => ({held: [...held.keys()].map((name) => ({name}))}),
    };
    /** The page `name` closes: the browser releases its locks. */
    const close = (name: string) => [...held.keys()].filter((k) => k.endsWith(name)).forEach((k) => held.delete(k));
    return {stored, table, locks, close};
}
const entry = (key: string): ModelData => ({key, hierarchy: HIERARCHY, drawRanges: RANGES});

test("entries of closed pages are cleared, those of an open page are not", async () => {
    const {ModelRecords} = await import("@/state/model_worker/modelRecords");
    const {stored, table, locks, close} = browser();
    stored.set("unowned", entry("unowned"));
    const open = new ModelRecords(table, locks, "open");
    const closed = new ModelRecords(table, locks, "closed");
    open.put(entry("m"));
    closed.put(entry("m"));
    await settle();
    assert.deepEqual([...stored.keys()], ["open|m", "closed|m"], "the same model key on two pages is two entries");
    close("closed");

    const next = new ModelRecords(table, locks, "next");
    next.put(entry("n"));
    await settle();
    assert.deepEqual([...stored.keys()], ["open|m", "next|n"]);
    assert.deepEqual(await open.keys(), ["m"]);
    assert.equal((await open.get("m"))?.key, "m");
    open.remove("m");
    await settle();
    assert.deepEqual([...stored.keys()], ["next|n"]);
});

test("a model removed right after it was added leaves no entry, however slow the write", async () => {
    const {ModelRecords} = await import("@/state/model_worker/modelRecords");
    const {stored, table, locks} = browser();
    const slow = {...table, put: async (e: ModelData) => (await settle(), table.put(e))};
    const records = new ModelRecords(slow, locks, "page");
    records.put(entry("m"));
    records.remove("m");
    await settle();
    await settle();
    assert.equal(stored.size, 0);
});

test("without locks nothing is written: no page could tell later that it was left behind", async () => {
    const {ModelRecords} = await import("@/state/model_worker/modelRecords");
    const {stored, table} = browser();
    stored.set("unowned", entry("unowned"));
    const refused = {request: async () => Promise.reject(new Error("refused")), query: async () => ({})};
    for (const locks of [undefined, refused]) {
        const records = new ModelRecords(table, locks, "page");
        records.put(entry("m"));
        await settle();
    }
    assert.equal(stored.size, 0);
});

// --- when a model is let go -----------------------------------------------------------------------

const root = (key: string): TreeNodeData => ({id: key, name: key, children: [], model_key: key, node_name: null});
const list = (...keys: string[]) =>
    useTreeViewStore.getState().setTreeData({id: "__roots__", name: "", children: keys.map(root), model_key: null, node_name: null});

beforeEach(() => useTreeViewStore.getState().clearTreeData());

test("a model is let go when its root leaves the Scene tree, and only then", async () => {
    const {CachedModels} = await import("@/state/model_worker/cachedModels");
    const removed: string[] = [];
    const cached = new CachedModels((key) => void removed.push(key));
    await cached.add("a", async () => list("a"));
    await cached.add("b", async () => list("a", "b"));
    await cached.add("c", async () => list("a", "b", "c"));
    useTreeViewStore.getState().setRootLabelMode("id");
    assert.deepEqual(removed, [], "relabelled, not gone");
    list("a", "c");
    assert.deepEqual(removed, ["b"], "one unloaded");
    useTreeViewStore.getState().clearTreeData();
    assert.deepEqual(removed, ["b", "a", "c"], "all cleared");
    list("elsewhere");
    useTreeViewStore.getState().clearTreeData();
    assert.equal(removed.length, 3, "a root this page did not cache is not its to remove");
});

test("a result opened again under the same key keeps what the new load cached", async () => {
    const {CachedModels} = await import("@/state/model_worker/cachedModels");
    const removed: string[] = [];
    const cached = new CachedModels((key) => void removed.push(key));
    await cached.add("result", async () => list("result"));
    await cached.add("result", async () => {
        useTreeViewStore.getState().clearTreeData(); // the earlier load's root, while this one is cached
        list("result");
    });
    assert.deepEqual(removed, []);
    useTreeViewStore.getState().clearTreeData();
    assert.deepEqual(removed, ["result"]);
});

test("loading a model caches it in the worker, and clearing the scene's tree drops it there", async () => {
    // The worker's class behind a message channel, where the page expects its worker.
    const Comlink = await import("comlink");
    // Resolved by panelRealm's loader hook to a stub class.
    const workerUrl = new URL("../../state/model_worker/modelCache.worker.ts?worker&inline", import.meta.url).href;
    const {default: Worker} = (await import(workerUrl)) as {default: {prototype: Record<string, unknown>}};
    const {port1, port2} = new MessageChannel();
    for (const name of ["postMessage", "addEventListener", "removeEventListener"] as const) {
        Worker.prototype[name] = (...args: unknown[]) => (port1[name] as (...a: unknown[]) => void)(...args);
    }
    Comlink.expose(new ModelWorkerAPI(), port2 as unknown as import("comlink").Endpoint);
    port1.start();
    try {
        const {cacheAndBuildTree} = await import("@/state/model_worker/cacheModelUtils");
        const {modelStore} = await import("@/state/model_worker/modelStore");
        await cacheAndBuildTree("m", {id_hierarchy: HIERARCHY, draw_ranges_node0: RANGES.node0}, "box.glb");
        assert.deepEqual(await modelStore.getDrawRange("m", "node0", 4), ["1", 0, 30]);
        useTreeViewStore.getState().clearTreeData();
        assert.equal(await modelStore.getDrawRange("m", "node0", 4), null);
    } finally {
        port1.close();
    }
});
