// The stats panel over a scene the GPU culls: the renderer's stats() has the drawn and occluded counts as 0, and
// readCullStats gives them later. The panel shows those, asks seldom, and says so while it does not know them.
import assert from "node:assert/strict";
import {afterEach, beforeEach, mock, test} from "node:test";
import type {AdacppStats} from "@/viewport/adacpp/types";

const dom = await import("../fixtures/miniDom");
await import("../fixtures/panelRealm");

const React = (await import("react")).default;
const {act} = await import("react");
const {createRoot} = await import("react-dom/client");
const {useOptionsStore} = await import("@/state/optionsStore");
const {CullCounts} = await import("@/viewport/native/cullCounts");
const {NativeScene} = await import("@/viewport/native/nativeScene");
const {NativeStats} = await import("@/viewport/native/NativeStats");
const {statsText} = await import("@/viewport/native/statsText");

// The sparkline finds no canvas to draw on.
Object.assign(dom.MiniElement.prototype, {getContext: () => null});

const REFRESH_MS = 250;
const ENVIRONMENT = {adapter: "made up"};

type Answer = (s: AdacppStats) => void;
type Scene = (typeof NativeScene)["prototype"];

const stats = (over: Partial<AdacppStats> = {}): AdacppStats => ({
    geometries: 1, instances: 2, clustersTotal: 900, clustersDrawn: 0, trianglesTotal: 5000, trianglesDrawn: 0,
    clustersOccluded: 0, gpuCulled: true, drawCalls: 3, cullMs: 0.5, ...over,
});
const answer = (triangles: number, clusters: number, occluded: number) =>
    stats({trianglesDrawn: triangles, clustersDrawn: clusters, clustersOccluded: occluded, trianglesTotal: 1, drawCalls: 99});

/** A scene with a made-up renderer: `draw` a frame, `pending` the reads that have not answered. */
function sceneOf() {
    const pending: Answer[] = [];
    const made = {now: stats(), reads: 0, atOnce: null as AdacppStats | null, invalidated: 0};
    const counters = {callbacks: 0, drawn: 0, pointerMoves: 0, lastFrameTime: 0, gpuWaits: 0};
    const parts = {
        renderer: {
            stats: () => made.now,
            readCullStats: (cb: Answer) => {
                made.reads++;
                if (made.atOnce) cb(made.atOnce);
                else pending.push(cb);
            },
            render: () => {},
            delete: () => {},
        },
        cullCounts: new CullCounts(),
        frameCounters: counters,
        frameTiming: {at: 0, cpuMs: 0, gpuMs: 0},
        onFrame: new Set(),
        sceneEpoch: 0,
        samples: 4,
        recorder: null,
        invalidate: () => void made.invalidated++,
        environment: () => ENVIRONMENT,
        // What drawing and disposing touch besides.
        flushStates: () => {},
        advanceEffects: () => false,
        applySampleCount: () => false,
        drawOutline: () => {},
        trackInFlight: () => {},
        timeFrame: () => {},
        keepAlive: () => false,
        cleanups: [],
        detachResultLayers: () => {},
        submittedWorkDone: () => null,
        scratchRoom: {ptr: 0},
        pixelRoom: {ptr: 0},
        canvas: {remove: () => {}},
    };
    const scene = Object.create(NativeScene.prototype) as Scene;
    for (const [key, value] of Object.entries(parts)) Object.defineProperty(scene, key, {value, writable: true, configurable: true});
    const draw = () => scene._drawPreparedFrame(0, false);
    draw();
    return {scene, made, pending, draw};
}

const roots: {unmount(): void}[] = [];

async function open(scene: Scene) {
    const box = dom.container();
    const root = createRoot(box as unknown as Element);
    roots.push(root);
    await act(async () => root.render(<NativeStats scene={scene}/>));
    return {
        box,
        root,
        text: () => box.textContent,
    };
}

const refresh = (times = 1) => act(async () => mock.timers.tick(REFRESH_MS * times));
const show = (on: boolean) => act(async () => useOptionsStore.setState({showPerf: on}));

beforeEach(() => {
    mock.timers.enable({apis: ["setInterval"]});
    useOptionsStore.setState({showPerf: true});
});
afterEach(async () => {
    for (const root of roots.splice(0)) await act(async () => root.unmount());
    mock.timers.reset();
});

/** What Copy stats puts on the clipboard. */
async function copied(box: {querySelector(s: string): unknown}): Promise<string> {
    let text = "";
    const had = Object.getOwnPropertyDescriptor(globalThis, "navigator");
    Object.defineProperty(globalThis, "navigator", {configurable: true, value: {clipboard: {writeText: async (t: string) => void (text = t)}}});
    try {
        const button = box.querySelector('[data-testid="native-stats-copy"]') as Record<string, {onClick(): Promise<void>}>;
        const props = Object.keys(button).find((k) => k.startsWith("__reactProps$"))!;
        await act(async () => button[props].onClick());
    } finally {
        if (had) Object.defineProperty(globalThis, "navigator", had);
        else delete (globalThis as Record<string, unknown>).navigator;
    }
    return text;
}

test("the panel and Copy stats have the counts the GPU answered, and the rest from the newest frame", async () => {
    const {scene, pending, made, draw} = sceneOf();
    const {box, text} = await open(scene);
    pending.shift()!(answer(1234, 56, 7));
    await refresh();
    assert.match(text(), /tris 1\.2k \/ 5\.0k/);
    assert.match(text(), /clusters 56 \/ 900/);
    assert.match(text(), /occluded 7 clusters/);
    assert.match(text(), /draws 3 /);
    assert.match(await copied(box), /tris 1234 \/ 5000 · clusters 56 \/ 900 \(occluded 7\)\ndraws 3 /);
    // They stay while a newer frame is being read.
    draw();
    made.now = stats({drawCalls: 4});
    await refresh(2);
    assert.equal(pending.length, 1);
    assert.match(text(), /tris 1\.2k \/ 5\.0k.*draws 4 /);
});

test("unknown until the first answer, and a real 0 is 0", async () => {
    const {scene, pending} = sceneOf();
    const {box, text} = await open(scene);
    await refresh();
    assert.match(text(), /tris – \/ 5\.0k/);
    assert.match(text(), /clusters – \/ 900/);
    assert.match(text(), /occluded – clusters/);
    assert.match(await copied(box), /tris – \/ 5000 · clusters – \/ 900 \(occluded –\)/);
    pending.shift()!(answer(0, 0, 0));
    await refresh();
    assert.match(text(), /tris 0 \/ 5\.0k/);
    assert.match(text(), /clusters 0 \/ 900/);
    assert.match(text(), /occluded 0 clusters/);
});

test("one read at a time, also when the panel is closed and opened again", async () => {
    const {scene, made, pending, draw} = sceneOf();
    const {text} = await open(scene);
    for (let i = 0; i < 5; i++) {
        draw();
        await refresh();
    }
    assert.equal(made.reads, 1);
    await show(false);
    await show(true);
    await refresh(3);
    assert.equal(made.reads, 1);
    // Asked for by the panel that was closed: not shown, and the next read may go.
    pending.shift()!(answer(1234, 56, 7));
    await refresh();
    assert.equal(made.reads, 2);
    assert.match(text(), /tris – /);
    pending.shift()!(answer(2345, 67, 8));
    await refresh();
    assert.match(text(), /tris 2\.3k /);
});

test("at most one read a refresh, whatever is drawn in between, with an answer inside the call", async () => {
    const {scene, made, draw} = sceneOf();
    made.atOnce = answer(1234, 56, 7);
    const {text} = await open(scene);
    assert.match(text(), /tris 1\.2k /);
    const before = made.reads;
    for (let i = 0; i < 4; i++) {
        for (let f = 0; f < 15; f++) draw();
        await refresh();
    }
    assert.equal(made.reads - before, 4);
});

test("nothing is read, and no frame asked for, when nothing was drawn since", async () => {
    const {scene, made, pending, draw} = sceneOf();
    const {text} = await open(scene);
    pending.shift()!(answer(1234, 56, 7));
    const asked = made.invalidated;
    await refresh(8);
    assert.equal(made.reads, 1);
    assert.equal(made.invalidated, asked);
    assert.match(text(), /tris 1\.2k /);
    draw();
    await refresh();
    assert.equal(made.reads, 2);
});

test("a frame drawn while a read is under way is read next", async () => {
    const {scene, made, pending, draw} = sceneOf();
    await open(scene);
    draw();
    pending.shift()!(answer(1234, 56, 7));
    await refresh();
    assert.equal(made.reads, 2);
});

test("nothing is read with the panel closed", async () => {
    const {scene, made, draw} = sceneOf();
    await show(false);
    await open(scene);
    draw();
    await refresh(4);
    assert.equal(made.reads, 0);
});

test("without GPU culling the renderer's own counts show, and nothing is read", async () => {
    const {scene, made, draw} = sceneOf();
    made.now = stats({gpuCulled: false, trianglesDrawn: 4321, clustersDrawn: 65});
    const {box, text} = await open(scene);
    draw();
    await refresh(4);
    assert.equal(made.reads, 0);
    assert.match(text(), /tris 4\.3k \/ 5\.0kclusters 65 \/ 900draws 3 /);
    assert.doesNotMatch(text(), /occluded/);
    assert.match(await copied(box), /tris 4321 \/ 5000 · clusters 65 \/ 900 \(occluded 0\)/);
});

test("counts do not outlive GPU culling, nor does an answer still to come", async () => {
    const {scene, made, pending, draw} = sceneOf();
    const {text} = await open(scene);
    pending.shift()!(answer(1234, 56, 7));
    draw();
    await refresh();
    made.now = stats({gpuCulled: false, trianglesDrawn: 40, clustersDrawn: 6});
    draw();
    await refresh();
    assert.match(text(), /tris 40 \//);
    pending.shift()!(answer(2345, 67, 8));
    made.now = stats();
    draw();
    await refresh();
    assert.match(text(), /tris – /);
});

test("counts of a replaced scene are not those of the next one", async () => {
    const {scene, made, pending, draw} = sceneOf();
    const {text} = await open(scene);
    pending.shift()!(answer(1234, 56, 7));
    draw();
    await refresh();
    assert.equal(made.reads, 2);
    scene.sceneEpoch++;
    await refresh();
    assert.match(text(), /tris – /);
    pending.shift()!(answer(1234, 56, 7));
    await refresh(2);
    assert.match(text(), /tris – /, "the GPU still has the old scene's counts until a frame is drawn");
    assert.equal(made.reads, 2);
    draw();
    await refresh();
    pending.shift()!(answer(2345, 67, 8));
    await refresh();
    assert.match(text(), /tris 2\.3k /);
});

test("a scene replaced and drawn between two refreshes starts unknown as well", async () => {
    const {scene, pending, draw} = sceneOf();
    const {text} = await open(scene);
    pending.shift()!(answer(1234, 56, 7));
    await refresh();
    scene.sceneEpoch++;
    draw();
    await refresh();
    assert.match(text(), /tris – /);
});

test("another scene in the same panel does not take the first one's answer", async () => {
    const first = sceneOf();
    const second = sceneOf();
    const {root, text} = await open(first.scene);
    await act(async () => root.render(<NativeStats scene={second.scene}/>));
    first.pending.shift()!(answer(1234, 56, 7));
    await refresh();
    assert.match(text(), /tris – /);
    assert.equal(second.made.reads, 1);
});

test("an answer after the panel closed or the scene is gone changes nothing", async () => {
    const errors = mock.method(console, "error", () => {});
    const {scene, made, pending} = sceneOf();
    const {root, box} = await open(scene);
    await act(async () => root.unmount());
    scene.dispose();
    await act(async () => pending.shift()!(answer(1234, 56, 7)));
    await refresh(4);
    assert.equal(box.textContent, "");
    assert.equal(made.reads, 1);
    assert.equal(errors.mock.callCount(), 0);
    errors.mock.restore();
});

test("the text says a count that is not known with a dash", () => {
    const counters = {...stats(), trianglesDrawn: null, clustersDrawn: null, clustersOccluded: 0};
    const text = statsText({summary: null, rates: null, counters, heap: null, samples: 4, environment: {}});
    assert.match(text, /tris – \/ 5000 · clusters – \/ 900 \(occluded 0\)/);
});
