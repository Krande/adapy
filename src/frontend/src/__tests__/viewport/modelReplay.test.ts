// Loading the open models again into another viewport: what the reload does and what the user does meanwhile are told
// apart, and it always comes to an end.
import assert from "node:assert/strict";
import {mock, test} from "node:test";

await import("../fixtures/panelRealm");
const {clearModelJournal, loadedModelJournal, modelReplayRunning, modelReplaysEnded, onModelsChangedOutsideReplay, recordModelLoad, RELOAD_LIMIT_MS, replayModelJournal} =
    await import("@/components/viewer/sceneHelpers/loadedModelJournal");
await import("@/components/viewer/sceneHelpers/loadModel"); // here, and not within a test's first moments
const {changeFor, LoadTicket} = await import("@/components/viewer/sceneHelpers/loadTicket");
const {notifySceneCleared} = await import("@/plugins/sceneCleared");
const {useModelState} = await import("@/state/modelState");
const {sceneRecordHeld} = await import("@/state/sceneRecordHold");
const {useNativeViewport} = await import("@/viewport/native/nativeModel");

// The three.js-free viewport stands for the one on screen: it takes a model's bytes, and needs no scene here.
const nativeUp = () => useNativeViewport.setState({state: "active"});
const flush = async () => {
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
};
/** a.glb and b.glb open; the download of each waits for `arrive`. */
function twoModels() {
    clearModelJournal();
    useModelState.getState().clearLoadedSources();
    const waiting = new Map<string, () => void>();
    const fetchBefore = globalThis.fetch;
    globalThis.fetch = (async (url: string) => {
        await new Promise<void>((r) => waiting.set(url, r));
        return new Response(new Uint8Array([1]));
    }) as never;
    for (const [n, placement] of [["a.glb", "replace"], ["b.glb", "overlay"]] as const) {
        recordModelLoad({sourceName: n, bytes: {from: "url", url: n}, placement});
        useModelState.getState().registerLoadedSourceName(n);
    }
    nativeUp();
    return {
        waiting,
        arrive: async (url: string) => {
            while (!waiting.has(url)) await flush();
            waiting.get(url)!();
            waiting.delete(url);
            await flush();
        },
        done: () => {
            globalThis.fetch = fetchBefore;
            useNativeViewport.setState({state: "off", model: null});
            useModelState.getState().clearLoadedSources();
            clearModelJournal();
        },
    };
}
const open = () => [...useModelState.getState().loadedSourceNames];

test("what a replay does to the open models is not taken for the user's doing; what the user does is", async () => {
    const {arrive, done} = twoModels();
    let outside = 0;
    const off = onModelsChangedOutsideReplay(() => outside++);
    const replay = replayModelJournal([...loadedModelJournal().entries], () => true);
    await arrive("a.glb");
    assert.deepEqual(open(), ["a.glb"]);
    assert.equal(outside, 0);
    useModelState.getState().registerLoadedSourceName("c.glb");
    assert.equal(outside, 1, "opened");
    useModelState.getState().unregisterLoadedSource("a.glb");
    assert.equal(outside, 2, "closed");
    await arrive("b.glb");
    await replay;
    assert.equal(outside, 2);
    useModelState.getState().clearLoadedSources();
    assert.equal(outside, 3, "closed, with no replay running");
    off();
    done();
});

test("a model closed before a replay has loaded it stays closed", async () => {
    const {arrive, waiting, done} = twoModels();
    const replay = replayModelJournal([...loadedModelJournal().entries], () => true);
    await flush();
    useModelState.getState().unregisterLoadedSource("b.glb");
    await arrive("a.glb");
    await replay;
    assert.equal(waiting.size, 0, "it is not even asked for");
    assert.deepEqual(open(), ["a.glb"]);
    done();
});

test("a scene cleared by hand during a replay stays empty of what was still to come", async () => {
    const {arrive, waiting, done} = twoModels();
    let outside = 0;
    const off = onModelsChangedOutsideReplay(() => outside++);
    const replay = replayModelJournal([...loadedModelJournal().entries], () => true);
    while (!waiting.size) await flush();
    changeFor(new LoadTicket(undefined, true), () => notifySceneCleared({reason: null, replacing: true, overlaysRemoved: false}));
    assert.equal(outside, 0, "the replay's own clear");
    notifySceneCleared({reason: null, replacing: false, overlaysRemoved: true});
    assert.equal(outside, 1);
    await arrive("a.glb");
    await replay;
    assert.equal(waiting.size, 0);
    off();
    done();
});

test("a load that never ends is given up on: the replay ends and lets go of the scene's record", async () => {
    const {waiting, arrive, done} = twoModels();
    const {error, warn} = console;
    console.error = console.warn = () => {};
    mock.timers.enable({apis: ["setTimeout"]});
    try {
        const ended = modelReplaysEnded();
        const replay = replayModelJournal([...loadedModelJournal().entries], () => true);
        while (!waiting.size) await flush();
        mock.timers.tick(RELOAD_LIMIT_MS - 1);
        await flush();
        assert.equal(modelReplayRunning(), true, "a first model may take minutes, not half of one");
        assert.equal(waiting.has("b.glb"), false);
        mock.timers.tick(1);
        await arrive("b.glb");
        await replay;
        assert.equal(modelReplaysEnded(), ended + 1);
        assert.equal(modelReplayRunning(), false);
        assert.equal(sceneRecordHeld(), false);
        assert.ok(open().includes("b.glb"), "the model after it was loaded all the same");
    } finally {
        mock.timers.reset();
        Object.assign(console, {error, warn});
        done();
    }
});

test("a replay given up for another switch does not count as ended", async () => {
    const {arrive, waiting, done} = twoModels();
    const ended = modelReplaysEnded();
    let current = true;
    const replay = replayModelJournal([...loadedModelJournal().entries], () => current);
    while (!waiting.size) await flush();
    current = false;
    await arrive("a.glb");
    await replay;
    assert.equal(modelReplaysEnded(), ended);
    done();
});
