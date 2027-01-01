// A measurement of both viewports: what a page reloaded in the middle of one finds, and that every way it ends
// leaves the choice of renderer, the view and the marker as they were.
import assert from "node:assert/strict";
import {register} from "node:module";
import {test} from "node:test";

await import("../fixtures/panelRealm");
// The loader needs the bundler's workers. In its place one whose models are in at once.
const LOADER = `import {changeFor} from "./loadTicket";
import {recordModelLoad} from "./loadedModelJournal";
import {useModelState} from "@/state/modelState";
export const loadModel = async (source, ticket) => changeFor(ticket, () => {
    const {clearLoadedSources, registerLoadedSourceName} = useModelState.getState();
    if (source.placement === "replace") clearLoadedSources();
    recordModelLoad(source);
    registerLoadedSourceName(source.sourceName);
});`;
register("data:text/javascript," + encodeURIComponent(`export async function load(url, context, next) {
  if (/sceneHelpers\\/loadModel\\.ts/.test(url)) return {format: "module", source: ${JSON.stringify(LOADER)}, shortCircuit: true};
  return next(url, context);
}`));
const MARKER = "ada-view-cost-running";
sessionStorage.setItem(MARKER, "1"); // as a page left it that was reloaded in the middle

const {cancelViewCost, INTERRUPTED, startViewCost, useViewCostStore} = await import("@/state/viewCostStore");
const {useFeaAnimationStore} = await import("@/state/feaAnimationStore");
const {setRenderBackend, usePerfStore, useViewForNow} = await import("@/state/perfStore").then((m) => ({
    ...m, setRenderBackend: m.usePerfStore.getState().setRenderBackend,
}));
const {sceneRecordHeld} = await import("@/state/sceneRecordHold");
const {clearModelJournal, recordModelLoad, replayModelJournal, loadedModelJournal} = await import("@/components/viewer/sceneHelpers/loadedModelJournal");
const {useModelState} = await import("@/state/modelState");
const {setActiveViewport} = await import("@/viewport/api/viewportApi");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");
const {leaveWorkBehind, workLeftBehind} = await import("@/viewport/api/workLeftBehind");
type ViewMeasurer = import("@/viewport/api/viewMeasurer").ViewMeasurer;
type ViewCostProgress = import("@/state/viewCostStore").ViewCostProgress;
type ViewportApi = import("@/viewport/api/viewportApi").ViewportApi;

const element = () => ({style: {}, dataset: {}, appendChild() {}, addEventListener() {}, remove() {}, getContext: () => null});
Object.assign(globalThis.document, {createElement: element, addEventListener() {}, removeEventListener() {}, hidden: false});
const frame = (f: (t: number) => void) => setTimeout(() => f(performance.now()), 1);
Object.assign(globalThis, {requestAnimationFrame: frame, __adaViewCostBatches: 1});

/** A viewport whose frames take no time, and what a measurement has done to it and not undone. */
function viewport(onFrame: (n: number) => void = () => {}, kind: ViewportApi["kind"] = "three") {
    const left = {held: false, applied: 0, moved: false};
    let frames = 0;
    let lost: (() => void) | null = null;
    const measurer: ViewMeasurer = {
        container: element() as unknown as HTMLElement,
        modelTriangles: () => 24, size: () => [8, 8], samples: () => ({moving: 1, resting: 4}),
        hold: () => void (left.held = true), release: () => void (left.held = false),
        frame: () => {
            left.moved = true;
            const until = performance.now() + 2;
            while (performance.now() < until);
            onFrame(++frames);
        },
        counts: () => ({draws: 1, triangles: 24, culling: "none"}), cardDone: async () => {}, back: () => void (left.moved = false),
        variants: ["no-edges", "half-size"],
        apply: () => {
            left.applied++;
            return () => void left.applied--;
        },
        turn: () => void (left.moved = true), zoom: () => void (left.moved = true), drawn: () => performance.now(),
        lostBySwitch: () => null, coloredObjects: () => [], colorObjects: () => {},
        onLost: (l) => {
            lost = l;
            return () => void (lost = null);
        },
        dispose: () => Object.assign(left, {held: false, moved: false}),
    };
    const api = {kind, measurer: async () => measurer, cameraPose: () => null, hiddenCount: () => 0} as unknown as ViewportApi;
    return {left, api, lose: () => lost?.()};
}

const asBefore = (left: object) => {
    assert.deepEqual(left, {held: false, applied: 0, moved: false}, "the view is given back as it was");
    assert.equal(useViewForNow.getState().backend, null);
    assert.equal(sessionStorage.getItem(MARKER), null);
    assert.equal(sceneRecordHeld(), false);
    assert.equal(useViewCostStore.getState().progress, null);
};

test("a page reloaded in the middle says so once", () => {
    assert.equal(useViewCostStore.getState().notice, INTERRUPTED);
    assert.equal(sessionStorage.getItem(MARKER), null);
});

test("a result on screen is not handed over: the one view is measured and the reason given", async () => {
    const {api, left} = viewport(() => assert.equal(sessionStorage.getItem(MARKER), "1"));
    const off = setActiveViewport(api);
    useFeaAnimationStore.setState({sessionActive: true});
    // Without WebGPU that would be the reason: here it is there.
    Object.defineProperty(navigator, "gpu", {value: {requestAdapter: async () => ({})}, configurable: true});
    await startViewCost("three");
    const {result, notice} = useViewCostStore.getState();
    assert.equal(notice, null);
    assert.deepEqual(result?.views.map((v) => v.view), ["three"]);
    assert.deepEqual(Object.keys(result!.views[0].parts), ["as-is", "no-edges", "half-size", "as-is-again"]);
    assert.match(result!.notMeasured!, /adacpp WebGPU was not: an analysis result can't be handed over to it\./);
    asBefore(left);
    useFeaAnimationStore.setState({sessionActive: false});
    off();
});

for (const [how, end, said] of [
    ["Cancel", cancelViewCost, /^Cancelled\. Your view is unchanged\.$/],
    ["a renderer chosen meanwhile", () => setRenderBackend("three"), /you chose a renderer/],
] as const) {
    test(`${how} ends it with everything put back`, async () => {
        const {api, left} = viewport((n) => void (n === 12 && end()));
        const off = setActiveViewport(api);
        await startViewCost("three");
        assert.match(useViewCostStore.getState().notice ?? "", said);
        assert.equal(useViewCostStore.getState().result, null);
        assert.equal(usePerfStore.getState().renderBackend, "three");
        asBefore(left);
        off();
    });
}

test("a view lost while it is measured ends it, and says which", async () => {
    const view = viewport((n) => void (n === 12 && view.lose()));
    const off = setActiveViewport(view.api);
    await startViewCost("three");
    assert.match(useViewCostStore.getState().notice ?? "", /^three\.js \(WebGL\) couldn't be measured: its 3D view was lost/);
    asBefore(view.left);
    off();
});

test("a WebGPU view lost while it is measured first is named, and the models its fallback loads are not the user's change", async () => {
    clearModelJournal();
    recordModelLoad({sourceName: "a.glb", bytes: {from: "bytes", bytes: new Uint8Array([1])}});
    const models = useModelState.getState();
    models.registerLoadedSourceName("a.glb");
    setRenderBackend("adacpp-native");
    useNativeViewport.setState({state: "active"});
    const fallback = viewport();
    let offFallback = () => {};
    const view = viewport((n) => {
        if (n !== 12) return;
        // What the page does then: three.js comes up and loads the models again.
        useNativeViewport.setState({state: "failed"});
        view.lose();
        off();
        offFallback = setActiveViewport(fallback.api);
        void replayModelJournal(loadedModelJournal().entries, () => true);
    }, "native");
    const off = setActiveViewport(view.api);
    await startViewCost("native");
    const {result, notice} = useViewCostStore.getState();
    assert.equal(notice, "adacpp WebGPU couldn't be measured: its 3D view was lost while measuring.");
    assert.equal(result, null);
    assert.equal(usePerfStore.getState().renderBackend, "adacpp-native", "the choice stays");
    asBefore(fallback.left);
    offFallback();
    setRenderBackend("three");
});

test("models the user opens or closes end it, also where WebGPU had failed before", async () => {
    for (const state of ["off", "failed"] as const) {
        useNativeViewport.setState({state});
        const {api, left} = viewport((n) => void (n === 12 && useModelState.getState().registerLoadedSourceName(`${state}.glb`)));
        const off = setActiveViewport(api);
        await startViewCost("three");
        const {result, notice} = useViewCostStore.getState();
        assert.equal(notice, "Stopped: the open models changed.");
        assert.equal(result, null);
        asBefore(left);
        off();
    }
    useNativeViewport.setState({state: "off"});
    useModelState.getState().clearLoadedSources();
    clearModelJournal();
});

/** A measurement that starts on `first`, whose frames are still being drawn when the other view is up: until `drawn`
 *  is called. Ends the wait itself when the test is over. */
function switchedFrom(first: ViewportApi["kind"]) {
    useModelState.getState().clearLoadedSources();
    recordModelLoad({sourceName: "a.glb", bytes: {from: "bytes", bytes: new Uint8Array([1])}});
    useModelState.getState().registerLoadedSourceName("a.glb");
    Object.defineProperty(navigator, "gpu", {value: {requestAdapter: async () => ({})}, configurable: true});
    Object.assign(globalThis.document, {createElement: () => ({...element(), getContext: () => ({getExtension: () => null})})});
    const backend = {three: "three", native: "adacpp-native"} as const;
    setRenderBackend(backend[first]);
    useNativeViewport.setState({state: "active"});
    let drawn = () => {}, frames = 0;
    const from = viewport(() => {}, first);
    const to = viewport(() => void frames++, first === "three" ? "native" : "three");
    let off = setActiveViewport(from.api);
    // What the page does when the view changes: the other comes up, loads the models, and the first leaves its frames.
    const offView = useViewForNow.subscribe((s, p) => {
        if (s.backend === p.backend || (s.backend ?? backend[first]) === (p.backend ?? backend[first])) return;
        const away = s.backend !== null && s.backend !== backend[first];
        off();
        off = setActiveViewport({...(away ? to : from).api}); // a view that comes back is another object
        if (away) leaveWorkBehind(new Promise<void>((done) => void (drawn = done)));
        void replayModelJournal(loadedModelJournal().entries, () => true);
    });
    return {
        from, to, measured: () => frames, drawn: () => drawn(),
        /** What a measurement under way says when it waits for frames; null when it ends without. */
        waits: () => new Promise<ViewCostProgress | null>((done) => {
            const offStore = useViewCostStore.subscribe(({progress}) => {
                if (progress && !progress.part.startsWith("Waiting")) return;
                offStore();
                done(progress);
            });
        }),
        end() {
            drawn();
            offView();
            off();
            setRenderBackend("three");
            useNativeViewport.setState({state: "off"});
            useModelState.getState().clearLoadedSources();
            clearModelJournal();
            Object.assign(globalThis.document, {createElement: element});
        },
    };
}

for (const [first, name] of [["three", "three.js (WebGL)"], ["native", "adacpp WebGPU"]] as const) {
    test(`the second view is measured when the frames of ${name} are drawn, and not before`, async () => {
        const run = switchedFrom(first);
        const ended = startViewCost(first);
        assert.equal((await run.waits())?.part, `Waiting for the last frames of ${name}`);
        await new Promise((r) => setTimeout(r, 200));
        assert.equal(run.measured(), 0);
        run.drawn();
        await ended;
        assert.ok(run.measured() > 0);
        const {result, notice} = useViewCostStore.getState();
        assert.deepEqual([result?.views.length, result?.notMeasured, notice], [2, null, null]);
        asBefore(run.to.left);
        run.end();
    });
}

test("frames that take too long leave the second view without a number, and the reason is said", async () => {
    const run = switchedFrom("three");
    const {now} = performance;
    const ended = startViewCost("three");
    await run.waits();
    performance.now = () => now.call(performance) + 61_000;
    try {
        await ended;
    } finally {
        performance.now = now;
    }
    const {result} = useViewCostStore.getState();
    assert.equal(run.measured(), 0);
    assert.deepEqual(result?.views.map((v) => v.view), ["three"]);
    assert.equal(result?.notMeasured, "adacpp WebGPU couldn't be measured: the last frames of three.js (WebGL) were still being drawn after a minute.");
    asBefore(run.to.left);
    run.end();
});

test("Cancel ends the wait for those frames", async () => {
    const run = switchedFrom("three");
    const ended = startViewCost("three");
    await run.waits();
    cancelViewCost();
    await ended;
    assert.equal(workLeftBehind(), true, "they are still being drawn");
    assert.equal(run.measured(), 0);
    assert.equal(useViewCostStore.getState().notice, "Cancelled. Your view is unchanged.");
    asBefore(run.from.left);
    run.end();
});
