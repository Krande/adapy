// When a load is given up, and what is on screen then, on both viewports: loads queued behind a slow renderer switch,
// loads that take the place of others, and models closed while they are loading. The loads are the real ones (the
// three.js viewport's down to its scene), only their downloads wait for the test.
import assert from "node:assert/strict";
import {register} from "node:module";
import {afterEach, beforeEach, mock, test} from "node:test";

await import("../fixtures/panelRealm");
// The model worker, answering each call at once, or when `treeGate` opens: the tree of a model is its root row.
const WORKER = `export default class {
  listeners = [];
  addEventListener(_, l) { this.listeners.push(l); }
  removeEventListener(_, l) { this.listeners = this.listeners.filter((o) => o !== l); }
  terminate() {}
  postMessage({id, path, argumentList}) {
    const key = argumentList?.[0]?.value;
    const value = path?.[0] === "buildHierarchy" ? {id: key, name: key, children: []} : undefined;
    (globalThis.treeGate ?? Promise.resolve()).then(() => [...this.listeners].forEach((l) => l({data: {id, type: "RAW", value}})));
  }
}`;
register("data:text/javascript," + encodeURIComponent(`export async function load(url, context, next) {
  if (/\\?worker/.test(url)) return {format: "module", source: ${JSON.stringify(WORKER)}, shortCircuit: true};
  return next(url, context);
}`));

const THREE = await import("three");
const journal = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
const {clearScene} = await import("@/utils/scene/handlers/clear_scene");
const {unload_source_from_scene} = await import("@/utils/scene/handlers/unload_source_from_scene");
const {useModelState} = await import("@/state/modelState");
const {useAnimationStore} = await import("@/state/animationStore");
const {useTreeViewStore} = await import("@/state/treeViewStore");
const {getViewerRuntime} = await import("@/state/viewerRuntime");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
await import("@/utils/scene/handlers/update_scene_from_message");
await import("@/utils/scene/fea/streaming/teardown");
await import("@/utils/scene/topologyTransparentView");
type Kind = "three" | "native";

/** One triangle, in a node called `name`; it moves when that begins with "moving". */
function glb(name: string): Uint8Array {
    const bin = new Uint8Array(new Float32Array([0, 0, 0, 1, 0, 0, 0, 1, 0]).buffer);
    const json = JSON.stringify({
        asset: {version: "2.0", ...(name.startsWith("moving") && {extras: {of: name}})}, scene: 0, scenes: [{nodes: [0]}], nodes: [{name, mesh: 0}],
        meshes: [{primitives: [{attributes: {POSITION: 0}}]}],
        accessors: [
            {bufferView: 0, componentType: 5126, count: 3, type: "VEC3", min: [0, 0, 0], max: [1, 1, 0]},
            {bufferView: 0, byteOffset: 8, componentType: 5126, count: 2, type: "SCALAR", min: [0], max: [1]},
            {bufferView: 0, componentType: 5126, count: 2, type: "VEC3"},
        ],
        ...(name.startsWith("moving") && {
            animations: [{name, channels: [{sampler: 0, target: {node: 0, path: "translation"}}], samplers: [{input: 1, output: 2}]}],
        }),
        bufferViews: [{buffer: 0, byteLength: 36}], buffers: [{byteLength: 36}],
    });
    const text = new TextEncoder().encode(json.padEnd(Math.ceil(json.length / 4) * 4));
    const out = new Uint8Array(28 + text.length + bin.length), view = new DataView(out.buffer);
    [0x46546c67, 2, out.length, text.length, 0x4e4f534a].forEach((n, i) => view.setUint32(i * 4, n, true));
    out.set(text, 20);
    [bin.length, 0x004e4942].forEach((n, i) => view.setUint32(20 + text.length + i * 4, n, true));
    out.set(bin, 28 + text.length);
    return out;
}

const waiting = new Map<string, (ok: boolean) => void>();
const flush = async (n = 40) => {
    for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r));
};
/** Until the download of `name` waits for its answer. */
const asked = async (name: string) => {
    // (a time, as a first import can take many turns; only setTimeout is the test's)
    for (const end = performance.now() + 10_000; !waiting.has(name) && performance.now() < end; ) await flush(5);
    assert.ok(waiting.has(name), `${name} is being loaded`);
};
const arrive = async (name: string, ok = true) => {
    await asked(name);
    waiting.get(name)!(ok);
    waiting.delete(name);
    await flush();
};
const pass = async (seconds: number) => {
    mock.timers.tick(seconds * 1000);
    await flush();
};
const from = (sourceName: string, placement: "replace" | "overlay" | "replaceSource") =>
    ({sourceName, bytes: {from: "url" as const, url: `http://x/${sourceName}`}, placement, autoFitOverride: false});
const outcome = (load: Promise<unknown>) => load.then(() => "loaded", (e: Error) => e.name);

let native: string[] = [];
let ends: (() => void)[] = [];
let said: string[] = [];
let outside = 0;
const listed = () => [...useModelState.getState().loadedSourceNames].sort();
const recorded = () => journal.loadedModelJournal().entries.map((e) => e.sourceName).sort();
let onScreen: () => string[];

/** `names` open, and the renderer switched to `kind`, which loads them again. */
function switchTo(kind: Kind, names: string[]): Promise<void> {
    const scene = new THREE.Scene();
    if (kind === "three") getViewerRuntime().scene.current = scene;
    useNativeViewport.setState({state: kind === "native" ? "active" : "off", model: null});
    native = [];
    const off = useNativeViewport.subscribe(({model}, before) => {
        if (!model || model === before.model) return;
        native = [...(model.placement === "replace" ? [] : native), model.sourceName];
    });
    ends.push(off, setActiveViewport({
        kind, clearModels: () => void (native = []), unloadSource: (n: string) => void (native = native.filter((o) => o !== n)), onModelBoundsChange: () => () => {},
        overlays: () => ({}), billboards: () => ({}), modelBounds: () => null,
    } as never));
    onScreen = () => (kind === "native" ? native : scene.children.map((g) => `${g.children[0].children[0].name}.glb`)).slice().sort();
    names.forEach((n, i) => {
        journal.recordModelLoad(from(n, i ? "overlay" : "replace"));
        useModelState.getState().registerLoadedSourceName(n);
    });
    outside = 0;
    return journal.replayModelJournal([...journal.loadedModelJournal().entries], () => true);
}
/** What is on screen, what is listed and what a next switch would load are `names`, and nothing else. */
function only(...names: string[]): void {
    assert.deepEqual({onScreen: onScreen(), listed: listed(), recorded: recorded()}, {onScreen: names, listed: names, recorded: names});
    const roots = useTreeViewStore.getState().treeData;
    if (getViewerRuntime().scene.current) {
        assert.equal(roots ? (roots.children?.length || 1) : 0, names.length, "rows of the Scene tree");
        assert.equal(getViewerRuntime().modelKeyMap.current?.size ?? 0, names.length);
    }
}

const {error, warn, log} = console;
const {fetch} = globalThis;
beforeEach(() => {
    said = [];
    console.error = console.warn = (...args: unknown[]) => {
        const text = args.map(String).join(" ");
        if (/^\[(loadModel|viewport switch)\]/.test(text)) said.push(text); // (and not what three.js misses in the files)
    };
    console.log = () => {};
    globalThis.requestAnimationFrame ??= ((f: () => void) => setTimeout(f, 0)) as never;
    globalThis.fetch = (async (input: string | Request) => {
        const address = typeof input === "string" ? input : input.url;
        const name = address.split("/").pop()!;
        const ok = await new Promise<boolean>((r) => waiting.set(name, r));
        const file = async () => (address.startsWith("blob:") ? (await fetch(address)).arrayBuffer() : (glb(name.replace(".glb", "")) as BodyInit));
        const answer = new Response(ok ? await file() : null, {status: ok ? 200 : 404});
        return Object.defineProperty(answer, "body", {value: undefined}); // (no progress events here)
    }) as typeof fetch;
    ends.push(journal.onModelsChangedOutsideReplay(() => outside++));
    mock.timers.enable({apis: ["setTimeout"]});
});
afterEach(async () => {
    waiting.forEach((r) => r(false));
    await flush();
    await pass(1300);
    waiting.forEach((r) => r(false));
    await flush();
    waiting.clear();
    mock.timers.reset();
    await clearScene();
    ends.forEach((f) => f());
    ends = [];
    journal.clearModelJournal();
    getViewerRuntime().scene.current = null;
    useNativeViewport.setState({state: "off", model: null});
    Object.assign(console, {error, warn, log});
    globalThis.fetch = fetch;
});

test("three: a model closed while its tree is built leaves no row, no extras and no group", async () => {
    const replay = switchTo("three", ["a.glb", "b.glb"]);
    let open!: () => void;
    Object.assign(globalThis, {treeGate: new Promise<void>((r) => (open = r))});
    await arrive("a.glb");
    unload_source_from_scene("a.glb");
    open();
    Object.assign(globalThis, {treeGate: undefined});
    await arrive("b.glb");
    await replay;
    only("b.glb");
    assert.deepEqual(Object.keys(useModelState.getState().assetExtrasByName), []);
});

/** A load of bytes in memory, whose reading waits for the test as a download does: `arrive(late.file())`. */
function fromMemory(sourceName: string, extra: object = {}) {
    let url = "";
    const {createObjectURL} = URL;
    URL.createObjectURL = (blob) => (url = createObjectURL(blob));
    ends.push(() => void (URL.createObjectURL = createObjectURL));
    const load = loadModel({sourceName, bytes: {from: "bytes", bytes: glb("moving-late")}, placement: "replace", autoFitOverride: false, ...extra});
    return {load, file: () => url.split("/").pop()!};
}

for (const [held, name] of [["preparation", "late.glb"], ["tree", "late.glb"], ["preparation", "moving.glb"]] as const) {
    test(`three: a model from memory (${name}), replaced during its ${held}, is freed and takes nothing from the newer one`, async () => {
        switchTo("three", []);
        let open!: () => void;
        const gate = new Promise<void>((r) => (open = r));
        const freed: string[] = [];
        let parts = 0;
        const prepareHook = async (root: InstanceType<typeof THREE.Object3D>) => {
            root.traverse((o) => {
                const {geometry} = o as {geometry?: InstanceType<typeof THREE.BufferGeometry>};
                if (geometry) (parts++, geometry.addEventListener("dispose", () => freed.push(o.name)));
            });
            if (held === "preparation") await gate;
        };
        if (held === "tree") Object.assign(globalThis, {treeGate: gate});
        const late = fromMemory(name, {prepareHook});
        await flush();
        await arrive(late.file());
        assert.ok(parts > 0, "it is being built");
        await pass(120); // nothing else is wanted: it may take its time
        const lateEnd = outcome(late.load);
        const newer = loadModel({...from("moving.glb", "replace"), prepareHook: undefined});
        await pass(30);
        assert.equal(await lateEnd, "NotWanted");
        await arrive("moving.glb");
        if (held === "preparation") {
            await newer;
            only("moving.glb");
        }
        open();
        Object.assign(globalThis, {treeGate: undefined});
        await newer;
        await flush();
        only("moving.glb");
        assert.ok(freed.length >= parts, `its geometries are freed: ${freed.length} of ${parts}`);
        assert.equal(useAnimationStore.getState().hasAnimation, true, "the newer model's animation is there to play");
        assert.equal(getViewerRuntime().animationController.current!.getAnimationNames().length, 1);
        assert.ok(useModelState.getState().assetExtrasByName["moving.glb"], "and its extras");
        assert.deepEqual(Object.keys(useModelState.getState().assetExtrasByName), ["moving.glb"]);
    });
}

test("native: a model from memory, replaced while it is read, is not handed to the viewport", async () => {
    switchTo("native", []);
    const late = fromMemory("late.glb");
    await flush();
    await asked(late.file());
    const lateEnd = outcome(late.load);
    const newer = loadModel(from("new.glb", "replace"));
    await pass(30);
    assert.equal(await lateEnd, "NotWanted");
    await arrive("new.glb");
    await newer;
    await arrive(late.file());
    only("new.glb");
});

for (const kind of ["three", "native"] as const) {
    test(`${kind}: a "replaceSource" waits for a slow switch, and takes no other model off`, async () => {
        const replay = switchTo(kind, ["a.glb", "b.glb"]);
        await asked("a.glb");
        const mine = loadModel(from("mine.glb", "replaceSource"));
        await pass(60);
        assert.equal(waiting.has("mine.glb"), false, "it doesn't run beside the load that replaces the scene");
        await arrive("a.glb");
        await arrive("b.glb");
        await arrive("mine.glb");
        await Promise.all([replay, mine]);
        only("a.glb", "b.glb", "mine.glb");
        assert.deepEqual(said, []);
    });

    test(`${kind}: of three queued loads the last one doesn't drop the second, whose window begins when it does`, async () => {
        switchTo(kind, []);
        const loads = ["a.glb", "b.glb", "c.glb"].map((n) => outcome(loadModel(from(n, "replaceSource"))));
        await asked("a.glb");
        await pass(20);
        await arrive("a.glb");
        await asked("b.glb");
        await pass(20);
        await arrive("b.glb");
        await asked("c.glb");
        await pass(20);
        await arrive("c.glb");
        assert.deepEqual(await Promise.all(loads), ["loaded", "loaded", "loaded"]);
        only("a.glb", "b.glb", "c.glb");
    });

    test(`${kind}: a "replace" by the user during a slow switch: only its model is there at the end`, async () => {
        const replay = switchTo(kind, ["a.glb", "b.glb"]);
        await asked("a.glb");
        const mine = loadModel(from("mine.glb", "replace"));
        await pass(30);
        await asked("mine.glb");
        assert.equal(waiting.has("b.glb"), false);
        await arrive("mine.glb");
        await arrive("a.glb"); // late
        await flush();
        assert.equal(waiting.has("b.glb"), false, "nor are the others asked for");
        await Promise.all([mine, replay]);
        only("mine.glb");
        assert.ok(outside > 0, "the user's doing");
        assert.ok(said.some((s) => s.includes("a.glb") && s.includes("replaced")), `the console names it: ${said}`);
    });

    test(`${kind}: and one that comes between two models of the switch`, async () => {
        const replay = switchTo(kind, ["a.glb", "b.glb", "c.glb"]);
        await asked("a.glb");
        const mine = loadModel(from("mine.glb", "replace"));
        await arrive("a.glb");
        await flush();
        await arrive("mine.glb");
        if (waiting.has("b.glb")) await arrive("b.glb"); // late
        await flush();
        assert.equal(waiting.has("c.glb"), false);
        await Promise.all([mine, replay]);
        only("mine.glb");
    });

    test(`${kind}: a load that never settles is given up when its window ends, and the next one runs`, async () => {
        switchTo(kind, []);
        const loads = ["never.glb", "b.glb"].map((n) => outcome(loadModel(from(n, "replaceSource"))));
        await asked("never.glb");
        await pass(29);
        assert.equal(waiting.has("b.glb"), false);
        await pass(1);
        await arrive("b.glb");
        assert.deepEqual(await Promise.all(loads), ["ReplaceTimedOut", "loaded"]);
        await arrive("never.glb", false); // it fails, long after: nothing of what is there now is its to clear
        only("b.glb");
    });

    test(`${kind}: a model of a switch that never comes is said, and the others are there without it`, async () => {
        const replay = switchTo(kind, ["a.glb", "b.glb"]);
        await asked("a.glb");
        await pass(600);
        await arrive("b.glb");
        await replay;
        await arrive("a.glb");
        only("b.glb");
        assert.ok(said.some((s) => s.includes("a.glb")), "the console names it");
        assert.equal(journal.modelsNotReopened(), true);
        assert.equal(outside, 0);
    });

    for (const [which, closed, left] of [["the first", "a.glb", ["b.glb", "c.glb"]], ["a later one", "b.glb", ["a.glb", "c.glb"]]] as const) {
        test(`${kind}: a model closed during its own load of a switch stays closed (${which})`, async () => {
            const replay = switchTo(kind, ["a.glb", "b.glb", "c.glb"]);
            if (closed === "b.glb") await arrive("a.glb");
            await asked(closed);
            unload_source_from_scene(closed);
            assert.ok(outside > 0, "the user's doing");
            await flush();
            for (const n of left) if (n !== "a.glb") await arrive(n);
            await arrive(closed);
            await replay;
            only(...left);
            assert.equal(journal.modelsNotReopened(), false, "nothing is missing");
        });
    }

    for (const [how, close] of [["closed", () => unload_source_from_scene("a.glb")], ["cleared by hand", () => clearScene()]] as const) {
        test(`${kind}: the only model, ${how} during its own load, stays away`, async () => {
            const replay = switchTo(kind, ["a.glb"]);
            await asked("a.glb");
            await close();
            assert.ok(outside > 0, "the user's doing");
            await arrive("a.glb");
            await replay;
            only();
        });
    }

    test(`${kind}: a model compiled anew while its old one is still to come back is there once, the new one`, async () => {
        const replay = switchTo(kind, ["a.glb", "b.glb"]);
        await asked("a.glb");
        const mine = loadModel({...from("b.glb", "replaceSource"), bytes: {from: "url", url: "http://x/new"}});
        await arrive("a.glb");
        await arrive("new");
        if (waiting.has("b.glb")) await arrive("b.glb");
        await Promise.all([replay, mine]);
        assert.deepEqual(listed(), ["a.glb", "b.glb"]);
        assert.equal(onScreen().length, 2);
        assert.deepEqual(recorded(), ["a.glb", "b.glb"]);
        assert.deepEqual(journal.loadedModelJournal().entries.find((e) => e.sourceName === "b.glb")!.bytes, {from: "url", url: "http://x/new"});
    });

    test(`${kind}: ordinary loads: a replace, one beside it, a replace of everything`, async () => {
        switchTo(kind, []);
        for (const [name, placement, now] of [["a.glb", "replace", ["a.glb"]], ["b.glb", "overlay", ["a.glb", "b.glb"]], ["c.glb", "replace", ["c.glb"]]] as const) {
            const load = loadModel(from(name, placement));
            await arrive(name);
            await load;
            only(...now);
        }
        assert.equal(journal.modelReplayRunning(), false);
        assert.deepEqual(said, []);
    });
}
