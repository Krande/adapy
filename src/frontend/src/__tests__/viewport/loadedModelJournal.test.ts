// The loads a switch between the three.js viewport and the three.js-free one loads again.
import assert from "node:assert/strict";
import {test} from "node:test";

import {clearModelJournal, loadedModelJournal, modelReplayRunning, modelReplaysEnded, recordModelLoad, replayModelJournal} from "@/components/viewer/sceneHelpers/loadedModelJournal";
import {changeFor, LoadTicket} from "@/components/viewer/sceneHelpers/loadTicket";
import {useModelState} from "@/state/modelState";
import {holdSceneRecord, onSceneRecordReleased, sceneRecordHeld} from "@/state/sceneRecordHold";

const names = () => loadedModelJournal().entries.map((e) => e.sourceName);

test("a replace starts the list over, an overlay joins it and replaces an earlier load of its source", () => {
    clearModelJournal();
    recordModelLoad({sourceName: "a.glb", bytes: {from: "url", url: "blob:a"}});
    recordModelLoad({sourceName: "b.glb", bytes: {from: "url", url: "blob:b"}, placement: "overlay"});
    recordModelLoad({sourceName: "c.glb", bytes: {from: "storage", scope: "s", glbKey: "c.glb"}, placement: "overlay"});
    assert.deepEqual(names(), ["a.glb", "b.glb", "c.glb"]);
    recordModelLoad({sourceName: "b.glb", bytes: {from: "url", url: "blob:b2"}, placement: "overlay"});
    assert.deepEqual(names(), ["a.glb", "c.glb", "b.glb"]);
    assert.deepEqual(loadedModelJournal().entries[2].bytes, {from: "url", url: "blob:b2"});
    recordModelLoad({sourceName: "d.glb", bytes: {from: "bytes", bytes: new Uint8Array([1])}});
    assert.deepEqual(names(), ["d.glb"]);
    clearModelJournal();
});

test("a replay records no admin metrics", () => {
    clearModelJournal();
    recordModelLoad({sourceName: "a.glb", bytes: {from: "storage", scope: "s", glbKey: "a.glb"}, metrics: true});
    assert.equal(loadedModelJournal().entries[0].metrics, false);
    clearModelJournal();
});

test("a model unloaded from the viewer leaves the list; with nothing loaded the list is empty", () => {
    clearModelJournal();
    const ms = useModelState.getState();
    ms.clearLoadedSources();
    recordModelLoad({sourceName: "a.glb", bytes: {from: "url", url: "blob:a"}});
    ms.setLoadedSourceName("a.glb");
    recordModelLoad({sourceName: "b.glb", bytes: {from: "url", url: "blob:b"}, placement: "overlay"});
    ms.registerLoadedSourceName("b.glb");
    recordModelLoad({sourceName: "", bytes: {from: "url", url: "blob:unnamed"}, placement: "overlay"});
    assert.deepEqual(names(), ["a.glb", "b.glb", ""]);
    ms.unregisterLoadedSource("a.glb");
    assert.deepEqual(names(), ["b.glb", ""], "an unnamed load stays while something is loaded");
    ms.clearLoadedSources();
    assert.deepEqual(names(), []);
});

test("a replay still under way keeps the loads it has not made, so another switch brings every model back", async () => {
    clearModelJournal();
    useModelState.getState().clearLoadedSources();
    recordModelLoad({sourceName: "a.glb", bytes: {from: "bytes", bytes: new Uint8Array([1])}});
    recordModelLoad({sourceName: "b.glb", bytes: {from: "bytes", bytes: new Uint8Array([2])}, placement: "overlay"});
    const ended = modelReplaysEnded();
    const replay = replayModelJournal(loadedModelJournal().entries, () => true);
    assert.equal(modelReplayRunning(), true);
    assert.equal(sceneRecordHeld(), true, "a page that ends now restores the scene as it was before the switch");
    // What the first load's teardown does: every source leaves at once.
    changeFor(new LoadTicket(undefined, true), () => {
        useModelState.getState().registerLoadedSourceName("a.glb");
        useModelState.getState().clearLoadedSources();
    });
    assert.deepEqual(names(), ["a.glb", "b.glb"]);
    await replay.catch(() => undefined); // the loader itself needs the bundler's workers
    assert.equal(modelReplaysEnded(), ended + 1);
    assert.equal(modelReplayRunning(), false);
    assert.equal(sceneRecordHeld(), false);
    clearModelJournal();
});

test("the record of the scene is released once, when its last hold ends", () => {
    let released = 0;
    const off = onSceneRecordReleased(() => released++);
    const [first, second] = [holdSceneRecord(), holdSceneRecord()];
    first();
    first();
    assert.equal(sceneRecordHeld(), true);
    assert.equal(released, 0);
    second();
    assert.equal(released, 1);
    off();
});
