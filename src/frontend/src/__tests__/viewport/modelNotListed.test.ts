// A model the WebGPU view draws and the panels cannot list: the user is told, and no panel goes on showing the
// rows of the model before it.
import assert from "node:assert/strict";
import {register} from "node:module";
import {beforeEach, test} from "node:test";

// The worker that builds a model's rows: `globalThis.buildRows`, as a test sets it.
register("data:text/javascript," + encodeURIComponent(`
export async function load(url, context, next) {
  if (/model_worker\\/modelStore\\.ts$/.test(url))
    return { format: "module", shortCircuit: true, source: "export const modelStore = { add: async () => {}, remove: async (key) => void globalThis.uncached.push(key), buildHierarchy: async () => globalThis.buildRows() };" };
  return next(url, context);
}
`));

await import("../fixtures/panelRealm");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {useObjectInfoStore} = await import("@/state/objectInfoStore");
const {useTreeViewStore} = await import("@/state/treeViewStore");
const {onModelLoaded} = await import("@/viewport/api/viewportApi");
const {announceNativeModel} = await import("@/viewport/native/announceNativeModel");
// Hears of the model before the panels do, and may fail.
let other = () => {};
onModelLoaded(() => other());
const {installViewportPanelBridge} = await import("@/components/viewer/sceneHelpers/viewportPanelBridge");
const {removeModelRoot} = await import("@/utils/tree_view/removeModelRoot");
const {cacheAndBuildTree} = await import("@/state/model_worker/cacheModelUtils");
installViewportPanelBridge();

const TOLD = "The model is shown, but its objects could not be listed. Open it again to fill the lists.";
const tick = () => new Promise((r) => setTimeout(r, 10));
const row = (id: string, name: string) => ({id, name, children: [], model_key: null, node_name: null});
const roots = () => (useTreeViewStore.getState().treeData?.children ?? []).map((r) => r.source_name);
const model = (sourceName: string) => ({bytes: new Uint8Array(20), sourceName});
const good = {parsedExtras: {id_hierarchy: {"0": ["top", "*"]}}, sceneExtras: "", adaExtData: ""};
const unreadable = {...good, get parsedExtras(): never { throw new Error("unreadable"); }};

const uncached: string[] = [];
(globalThis as Record<string, unknown>).uncached = uncached;
let build = async (): Promise<object | null> => null;
(globalThis as Record<string, unknown>).buildRows = () => build();

beforeEach(async () => {
    other = () => {};
    build = async () => row("1", "top");
    announceNativeModel(good, model("old.glb"), "old", false);
    await tick();
    assert.deepEqual(roots(), ["old.glb"]);
    useObjectInfoStore.getState().setName("old beam");
    useNoticeToastStore.getState().dismiss();
});

const FAILURES: Record<string, () => object> = {
    "its contents cannot be read": () => {
        build = async () => null; // nothing in it to list
        return unreadable;
    },
    "its extras are no JSON": () => {
        build = async () => null;
        return {...good, parsedExtras: null, sceneExtras: "{"};
    },
    "its rows cannot be built": () => {
        build = async () => { throw new Error("worker"); };
        return good;
    },
};
for (const [why, scene] of Object.entries(FAILURES)) {
    test(`${why}: said, and the model before it is listed no more`, async (t) => {
        t.mock.method(console, "error", () => {});
        announceNativeModel(scene() as typeof good, model("new.glb"), "new", false);
        await tick();
        assert.equal(useNoticeToastStore.getState().message, TOLD);
        assert.deepEqual(roots(), []);
        assert.equal(useObjectInfoStore.getState().name, null);
    });
}

test("something else that fails on the model is said, and keeps it from no list", async (t) => {
    t.mock.method(console, "error", () => {});
    other = () => { throw new Error("labels"); };
    announceNativeModel(good, model("new.glb"), "new", false);
    await tick();
    assert.equal(useNoticeToastStore.getState().message, TOLD);
    assert.deepEqual(roots(), ["new.glb"]);
    assert.equal(useObjectInfoStore.getState().name, null);
});

test("a model that joins and cannot be listed leaves the rows of those on screen", async (t) => {
    t.mock.method(console, "error", () => {});
    build = async () => null;
    announceNativeModel(unreadable, model("second.glb"), "second", true);
    await tick();
    assert.equal(useNoticeToastStore.getState().message, TOLD);
    assert.deepEqual(roots(), ["old.glb"]);
    assert.equal(useObjectInfoStore.getState().name, "old beam");
});

test("a model that is listed says nothing", async () => {
    announceNativeModel(good, model("new.glb"), "new", false);
    await tick();
    assert.equal(useNoticeToastStore.getState().message, null);
    assert.deepEqual(roots(), ["new.glb"]);
});

/** A build that ends when told to. */
function heldBuild() {
    let end!: (rows: object | null) => void;
    let fail!: (err: unknown) => void;
    const rows = new Promise<object | null>((resolve, reject) => ([end, fail] = [resolve, reject]));
    return {build: () => rows, end, fail};
}

for (const own of ["succeeds", "fails"]) {
    test(`rows still being built when another model takes the place are not added, and the new one's build ${own}`, async (t) => {
        t.mock.method(console, "error", () => {});
        const [running, next] = [heldBuild(), heldBuild()];
        const builds = [running, next];
        build = () => builds.shift()!.build();
        announceNativeModel(good, model("running.glb"), "running", true); // its build runs
        announceNativeModel(good, model("waiting.glb"), "waiting", true); // and this one's waits for it
        await tick();
        uncached.length = 0;
        announceNativeModel(good, model("new.glb"), "new", false);
        announceNativeModel(good, model("joined.glb"), "joined", true);
        builds.push({...heldBuild(), build: async () => row("9", "top")});
        await tick();
        running.end(row("1", "top"));
        await tick();
        assert.deepEqual(roots(), [], "nothing of what is gone");
        if (own === "succeeds") next.end(row("5", "top"));
        else next.fail(new Error("worker"));
        await tick();
        assert.deepEqual(roots(), own === "succeeds" ? ["new.glb", "joined.glb"] : ["joined.glb"]);
        assert.deepEqual(uncached, ["old", "running", "waiting"], "nor is anything of it kept in the model cache");
    });
}

test("a build of a model that is gone says nothing when it fails", async (t) => {
    t.mock.method(console, "error", () => {});
    const gone = heldBuild();
    build = gone.build;
    announceNativeModel(good, model("gone.glb"), "gone", true);
    await tick();
    build = async () => row("5", "top");
    announceNativeModel(good, model("new.glb"), "new", false);
    gone.fail(new Error("worker"));
    await tick();
    assert.equal(useNoticeToastStore.getState().message, null);
    assert.deepEqual(roots(), ["new.glb"]);
});

test("removing the last listed model keeps the rows of one that is still being built", async () => {
    const joining = heldBuild();
    build = joining.build;
    announceNativeModel(good, model("joining.glb"), "joining", true);
    await tick();
    removeModelRoot((root) => root.source_name === "old.glb");
    assert.deepEqual(roots(), []);
    joining.end(row("5", "top"));
    await tick();
    assert.deepEqual(roots(), ["joining.glb"]);
});

test("a model that is put in the scene after its rows are built is listed, whatever was cleared meanwhile", async () => {
    const loading = heldBuild();
    build = loading.build;
    const done = cacheAndBuildTree("three-1", good.parsedExtras, "loading.glb", undefined, {inScene: false});
    await tick();
    useTreeViewStore.getState().clearTreeData();
    loading.end(row("5", "top"));
    await done;
    assert.deepEqual(roots(), ["loading.glb"]);
});

test("forgetting what is picked empties every field that describes it", () => {
    const store = useObjectInfoStore;
    const values = () => Object.entries(store.getState()).filter(([k, v]) => typeof v !== "function" && k !== "show_info_box");
    store.setState(Object.fromEntries(values().map(([k]) => [k, "set"])));
    store.getState().forgetPick();
    assert.ok(values().length >= 7);
    assert.deepEqual(values().filter(([, v]) => v !== null), []);
});
