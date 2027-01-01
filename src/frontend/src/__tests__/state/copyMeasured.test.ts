// A copy shared with a report while the renderer is switched and while both views are measured: it is read again and
// not opened again, what can't be read again stays on the screen, a loss is said once, and nothing that would find the
// copy is written anywhere. The reloads are the real ones; the page, the viewports and the server are stand-ins.
import assert from "node:assert/strict";
import {afterEach, beforeEach, test} from "node:test";

await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");
Object.assign(globalThis.window as object, {COMMS_MODE: "rest"});
const journal = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {loadModel} = await import("@/components/viewer/sceneHelpers/loadModel");
const {useModelState} = await import("@/state/modelState");
const {useNoticeToastStore} = await import("@/state/noticeToast");
const {usePerfStore, useViewForNow} = await import("@/state/perfStore");
const {sceneRecordHeld} = await import("@/state/sceneRecordHold");
const {useScopeStore} = await import("@/state/scopeStore");
const {startViewCost, useViewCostStore} = await import("@/state/viewCostStore");
const {hasNoStoredSource} = await import("@/utils/groups/localSources");
const {resetDirectStoreProbe} = await import("@/utils/scene/directStoreProbe");
const {readSceneRecord, updateSceneRecord} = await import("@/utils/scene/sceneRecord");
const {recordViewNow, startSceneRecording} = await import("@/utils/scene/sceneRestore");
const {resultText} = await import("@/utils/viewCost/resultText");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;
type Kind = ViewportApi["kind"];

const REPORT = "00000000-0000-4000-8000-000000000001", OPENING = "00000000-0000-4000-8000-000000000002";
const KEY = "00000000-0000-4000-8000-000000000003.glb";
const COPY = {sourceName: "copy.glb", bytes: {from: "storage" as const, scope: `report:${REPORT}.${OPENING}`, glbKey: KEY}, published: true, sharedCopy: true, metrics: false};
const OWN = {sourceName: "own.glb", bytes: {from: "url" as const, url: "http://x/own.glb"}};
const BACKEND = {three: "three", native: "adacpp-native"} as const;

const element = () => ({style: {}, dataset: {}, appendChild() {}, addEventListener() {}, remove() {}, getContext: () => ({getExtension: () => null})});
Object.assign(globalThis.document, {createElement: element, addEventListener() {}, removeEventListener() {}, hidden: false});
Object.assign(globalThis, {requestAnimationFrame: (f: (t: number) => void) => setTimeout(() => f(performance.now()), 1), __adaViewCostBatches: 1});
Object.defineProperty(navigator, "gpu", {value: {requestAdapter: async () => ({})}, configurable: true});
startSceneRecording();

/** Time that goes by for whoever looks at the clock, without anyone waiting for it. */
let skipped = 0;
const {now} = performance;
performance.now = () => now.call(performance) + skipped;
const until = async (what: () => unknown) => {
    for (const end = Date.now() + 20_000; !what(); await new Promise((r) => setTimeout(r, 5))) assert.ok(Date.now() < end, `waited for ${what}`);
};
const settle = () => new Promise((r) => setTimeout(r, 100));

/** Whether the server still gives the copy: read, or refused as its sharing or only this opening is over. */
let given: "yes" | "ended" | "too old";
/** What a load of the copy, not a look whether it can be read, does before it is answered. */
let onRead: () => Promise<void> | void;
/** Each request; and each message in the console. */
let asked: string[], written: string[], notices: string[];
let ends: (() => void)[] = [];
const {error, warn, info, log} = console;
const {fetch} = globalThis;

beforeEach(() => {
    [given, onRead, asked, written, notices, skipped] = ["yes", () => {}, [], [], [], 0];
    resetDirectStoreProbe();
    const write = (...args: unknown[]) => void written.push(args.map((a) => (a instanceof Error ? `${a.name}: ${a.message} ${a.stack}` : JSON.stringify(a) ?? String(a))).join(" "));
    Object.assign(console, {error: write, warn: write, info: write, log: write});
    globalThis.fetch = (async (input: unknown, init?: RequestInit) => {
        const url = decodeURIComponent(String(input));
        asked.push(`${init?.method ?? "GET"} ${url}`);
        const json = (status: number, body: unknown) => new Response(JSON.stringify(body), {status, headers: {"Content-Type": "application/json"}});
        if (url.endsWith("/share")) return json(200, {shared: given !== "ended", ended_by: "reporter", end_reason: "withdrawn", files: [{id: "f1", name: "copy.glb", state: "shared"}], openings: []});
        // (a file given as bytes is read from an address of the page's own, which no server answers)
        if (url.endsWith("/own.glb") || url.startsWith("blob:")) return new Response(new Uint8Array([1]));
        if (!url.includes("/blobs/")) return json(503, {detail: "no links"});
        if (!init?.signal) await onRead();
        // (a look goes by the status; a loader has the address in the message of its error)
        if (given !== "yes" && !init?.signal) throw new Error(`fetch for "${url}" responded with 410`);
        return new Response(new Uint8Array([1]), {status: given === "yes" ? 200 : 410});
    }) as typeof globalThis.fetch;
    ends.push(useNoticeToastStore.subscribe((s, p) => void (s.seq !== p.seq && s.message && notices.push(s.message))));
});
afterEach(async () => {
    ends.forEach((f) => f());
    ends = [];
    await until(() => !journal.modelReplayRunning());
    useModelState.getState().clearLoadedSources();
    journal.clearModelJournal();
    useNativeViewport.setState({state: "off", model: null});
    usePerfStore.getState().setRenderBackend("three");
    globalThis.fetch = fetch;
    Object.assign(console, {error, warn, info, log});
    localStorage.clear();
});

/** The page with a file and the copy open on the `first` viewport. Each view that comes up loads them again. */
async function page(first: Kind, onFrame: (view: Kind, n: number) => void = () => {}): Promise<Kind[]> {
    const views: Kind[] = [];
    let off = () => {};
    const show = (kind: Kind) => {
        views.push(kind);
        let frames = 0;
        const layer = new Proxy({}, {get: () => () => 0});
        const measurer = {
            container: element(), modelTriangles: () => 24, size: () => [8, 8], samples: () => ({moving: 1, resting: 4}),
            hold() {}, release() {}, back() {}, dispose() {}, turn: () => void (skipped += 500), zoom: () => void (skipped += 500), variants: [], apply: () => () => {},
            frame: () => {
                for (const end = now.call(performance) + 2; now.call(performance) < end; );
                onFrame(kind, ++frames);
            },
            counts: () => ({draws: 1, triangles: 24, culling: "none"}), cardDone: async () => {}, drawn: () => performance.now(), lostBySwitch: () => null,
            coloredObjects: () => [], colorObjects() {}, onLost: () => () => {},
        };
        useNativeViewport.setState({state: kind === "native" ? "active" : "off"});
        off();
        off = setActiveViewport({
            kind, measurer: async () => measurer, hiddenCount: () => 0, cameraPose: () => ({eye: [1, 2, 3], target: [0, 0, 0], up: [0, 0, 1], fovDeg: 40}), setCameraPose() {},
            overlays: () => layer, billboards: () => layer, clearModels() {}, unloadSource: () => true, captureState: () => ({selected: 0}), stateChange: () => null, modelBounds: () => null,
        } as unknown as ViewportApi);
    };
    useNativeViewport.setState({state: "active"});
    await loadModel({...OWN, placement: "replace"});
    await loadModel({...COPY, placement: "overlay"});
    assert.deepEqual([hasNoStoredSource("own.glb"), hasNoStoredSource("copy.glb")], [false, true]);
    usePerfStore.getState().setRenderBackend(BACKEND[first]);
    show(first);
    let switches = 0;
    const offView = useViewForNow.subscribe((s, p) => {
        const [to, from] = [s.backend ?? BACKEND[first], p.backend ?? BACKEND[first]];
        if (to === from) return;
        show(to === "three" ? "three" : "native");
        const mine = ++switches;
        void journal.replayModelJournal([...journal.loadedModelJournal().entries], () => switches === mine);
    });
    ends.push(offView, () => off());
    asked = [];
    return views;
}
const openings = () => asked.filter((a) => a.startsWith("POST") && a.endsWith("/open"));
const open = () => [...useModelState.getState().loadedSourceNames].sort();
const cost = () => useViewCostStore.getState();
/** What would find the copy again, wherever something is written. */
const traces = (text: string) => [REPORT, OPENING, KEY, "report:"].filter((t) => text.includes(t));
const kept = () => JSON.stringify([localStorage, sessionStorage].map((s) => Object.keys(s).map((k) => [k, s.getItem(k)])));

for (const first of ["three", "native"] as const) {
    test(`both views are measured with a copy open: it is read with the opening there is, and leaves no trace (${first} first)`, async () => {
        const current = {kind: "project" as const, id: "p1", name: "Test project"};
        useScopeStore.setState({current, available: [current]});
        updateSceneRecord("project:p1", (r) => ({...r, models: [{kind: "file", name: "own.glb"}]}));
        const storedMeanwhile: string[] = [];
        const views = await page(first, () => void storedMeanwhile.push(kept()));
        await startViewCost(first);
        assert.deepEqual([cost().result?.views.length, cost().result?.notMeasured, cost().notice], [2, null, null]);
        assert.equal(views.length, 3);
        assert.deepEqual(open(), ["copy.glb", "own.glb"]);
        assert.ok(asked.some((a) => a.includes(`${COPY.bytes.scope}/blobs/${KEY}`)), "it was read again");
        assert.deepEqual([openings(), notices], [[], []]);
        recordViewNow();
        assert.equal(sceneRecordHeld(), false);
        assert.deepEqual(readSceneRecord("project:p1").models.map((m) => (m as {name: string}).name), ["own.glb"]);
        const {result, notice, progress} = cost();
        for (const text of [resultText(result!), JSON.stringify({result, notice, progress}), JSON.stringify([usePerfStore.getState(), useViewForNow.getState()]), kept(), ...storedMeanwhile, ...written]) {
            assert.deepEqual(traces(text), []);
        }
        assert.ok(!resultText(result!).includes("copy.glb"));
    });
}

for (const [how, words] of [
    ["ended", "the sharing of a model with a report has ended"],
    ["too old", "a shared copy can't be read again: open it from the report once more"],
] as const) {
    for (const when of ["before", "while the first view is measured"] as const) {
        test(`a copy that can't be read again (${how}, ${when}) stays on the screen, and why is said`, async () => {
            const views = await page("three", () => void (when !== "before" && (given = how)));
            if (when === "before") given = how;
            await startViewCost("three");
            assert.deepEqual(views, ["three"], "the view was never switched");
            assert.deepEqual(open(), ["copy.glb", "own.glb"]);
            assert.deepEqual(cost().result?.views.map((v) => v.view), ["three"]);
            const {notMeasured} = cost().result!;
            assert.ok(notMeasured!.endsWith(`: ${words}.`), notMeasured!);
            assert.deepEqual([openings(), notices, traces(resultText(cost().result!) + written.join())], [[], [], []]);
        });
    }
}

test("a copy whose sharing ends during the switch is said to be gone once, not again on the way back", async () => {
    await page("three");
    onRead = () => void (given = "ended");
    await startViewCost("three");
    await until(() => notices.length);
    await settle();
    assert.deepEqual(notices, ["The reporter has stopped sharing this model."]);
    assert.deepEqual([open(), openings()], [["own.glb"], []]);
    assert.equal(cost().notice, "Not every model could be opened again.");
    assert.ok(written.some((w) => w.includes("copy.glb")), "the console says which model");
    assert.deepEqual(written.flatMap(traces), []);
});

test("a copy that is alone, and can't be read while its place is being cleared for a next switch, is said to be gone once", async () => {
    await page("native");
    useModelState.getState().unregisterLoadedSource("own.glb");
    given = "too old";
    const entries = () => [...journal.loadedModelJournal().entries];
    let next: Promise<void> | null = null;
    // The switch back comes as the first replay clears the scene after its load has failed.
    ends.push(useModelState.subscribe((s) => {
        if (!s.loadedSourceNames.size && written.some((w) => w.includes("viewport switch"))) next ??= journal.replayModelJournal(entries(), () => true);
    }));
    await journal.replayModelJournal(entries(), () => true);
    await next;
    await until(() => notices.length);
    await settle();
    assert.deepEqual(notices, ["The shared copy of copy.glb could not be read again. Open it from the report once more."]);
});

for (const [what, act] of [
    ["closed", () => void journal.modelClosed("copy.glb")],
    ["replaced", async () => void (await loadModel({sourceName: "next.glb", bytes: {from: "bytes", bytes: new Uint8Array([1])}, placement: "overlay"}), journal.replacedByResult())],
] as const) {
    test(`a copy the user has ${what} while it was on its way back is not said to be lost`, async () => {
        await page("native");
        let reached = false;
        let answer = () => {};
        onRead = () => ((reached = true), new Promise<void>((r) => (answer = r)));
        const replay = journal.replayModelJournal([...journal.loadedModelJournal().entries], () => true);
        await until(() => reached);
        await act();
        await replay;
        given = "ended";
        answer();
        await settle();
        assert.deepEqual(notices, []);
    });
}
