// The stats panel's frame recording on the three.js-free viewport: each slow frame gets the likeliest
// cause from what was recorded around it, and the summary to paste names them.
import {test} from "node:test";
import assert from "node:assert/strict";
import {analyze, cameraAt, cameraPath, FrameRecorder, recordingSummary, settingSegments, type MainThreadEntry, type RecordedFrame, type Settings} from "../../viewport/native/frameRecorder";

function frames(n: number, at = 1000, step = 1000 / 60): RecordedFrame[] {
    return Array.from({length: n}, (_, i) => ({
        index: i, rafTime: at + i * step, start: at + i * step, intervalMs: i ? step : NaN,
        prepareMs: 0.2, flushMs: 0.1, effectsMs: 0, renderMs: 1.5, listenersMs: 0.1, gpuMs: 4,
        moving: true, dragHeld: true, width: 1920, height: 1080, callbacks: 1, pointerMoves: 2,
        stats: null, heapMB: 200,
    }));
}

/** Frame `i` arrives `extra` ms late (later frames shift with it). */
function delay(fs: RecordedFrame[], i: number, extra: number): void {
    fs[i].intervalMs += extra;
    for (let k = i; k < fs.length; k++) fs[k].start += extra;
}

test("an even run has no slow frames", () => {
    const a = analyze(frames(120), []);
    assert.equal(a.slow.length, 0);
    assert.ok(Math.abs(a.fps! - 60) < 0.5, `fps ${a.fps}`);
    assert.equal(a.runs, 1);
});

test("a late frame after a long GPU frame is the GPU's", () => {
    const fs = frames(120);
    fs[59].gpuMs = 40;
    delay(fs, 60, 30);
    const a = analyze(fs, []);
    assert.deepEqual(a.slow.map((s) => [s.index, s.cause]), [[60, "gpu"]]);
});

test("a late frame after a long render on this thread is render-cpu", () => {
    const fs = frames(120);
    fs[59].renderMs = 25;
    delay(fs, 60, 20);
    assert.equal(analyze(fs, []).slow[0].cause, "render-cpu");
});

test("a load in the gap is named, before anything else", () => {
    const fs = frames(120);
    delay(fs, 60, 50);
    const load: MainThreadEntry = {kind: "load", name: "native:loadPrepared site-3", start: fs[59].start + 2, durationMs: 45};
    const a = analyze(fs, [load]);
    assert.equal(a.slow[0].cause, "load");
    assert.match(a.slow[0].detail, /native:loadPrepared site-3/);
    assert.deepEqual(a.loads.map((l) => [l.name, l.count]), [["native:loadPrepared", 1]]);
});

test("a long animation frame names the script that held the thread", () => {
    const fs = frames(120);
    delay(fs, 60, 60);
    const loaf: MainThreadEntry = {
        kind: "loaf", name: "long-animation-frame", start: fs[59].start + 1, durationMs: 70, blockingMs: 20,
        scripts: [{source: "rebuildTree tree.ts", durationMs: 55, invoker: "MessagePort.onmessage"}],
    };
    const a = analyze(fs, [loaf]);
    assert.equal(a.slow[0].cause, "main-thread");
    assert.match(a.slow[0].detail, /rebuildTree tree\.ts 55ms via MessagePort\.onmessage/);
    assert.equal(a.topScripts[0].source, "rebuildTree tree.ts");
});

test("a heap drop in the gap reads as garbage collection", () => {
    const fs = frames(120);
    delay(fs, 60, 30);
    fs[60].heapMB = 150;
    assert.equal(analyze(fs, []).slow[0].cause, "gc");
});

test("a gap with nothing to blame and no callback is the browser's", () => {
    const fs = frames(120);
    delay(fs, 60, 17);
    assert.equal(analyze(fs, []).slow[0].cause, "browser");
});

test("an idle gap starts a new run and is not slow", () => {
    const fs = frames(120);
    delay(fs, 60, 2000);
    fs[60].intervalMs = NaN;
    const a = analyze(fs, []);
    assert.equal(a.slow.length, 0);
    assert.equal(a.runs, 2);
});

test("the summary carries the causes and the worst frames", () => {
    const fs = frames(120);
    fs[59].gpuMs = 40;
    delay(fs, 60, 30);
    const text = recordingSummary({
        startedAt: "2026-12-18T10:00:00.000Z", durationMs: 2000, environment: {adapter: "test gpu", edgeLodPx: 48},
        frames: fs, mainThread: [], analysis: analyze(fs, []),
    });
    assert.match(text, /adapter=test gpu, edgeLodPx=48/);
    assert.match(text, /causes: gpu 1/);
    assert.match(text, /#60 .*gpu: previous frame's GPU 40\.0ms/);
});

test("a recording's camera path replays from its first frame, blended between frames, held at the ends", () => {
    const cam = (x: number, ortho = 0) => [x, 0, 0, 0, 0, 0, 0, 0, 1, 45, ortho];
    const path = cameraPath([
        {start: 1000},
        {start: 1010, camera: cam(0)},
        {start: 1030, camera: cam(10)},
        {start: 1050, camera: cam(20, 5)},
    ]);
    assert.deepEqual(path.map((p) => p.t), [0, 20, 40], "frames with no camera are left out, time from the first with one");
    assert.equal(cameraAt(path, -5)![0], 0);
    assert.equal(cameraAt(path, 10)![0], 5, "halfway between two frames: halfway between their cameras");
    assert.equal(cameraAt(path, 99)![0], 20);
    assert.equal(cameraAt(path, 25)![10], 0, "the ortho height jumps, it is not blended");
    assert.equal(cameraAt(path, 35)![10], 5);
    assert.deepEqual(cameraPath([{start: 1}]), []);
    assert.equal(cameraAt([], 0), null);
});
test("settings at the start and each change are kept, and the frames between changes are measured apart", () => {
    let settings: Settings = {nativeEdgesShown: true, pixelRatioCap: 2};
    const listeners = new Set<() => void>();
    const host = {
        frameCounters: {callbacks: 0, pointerMoves: 0},
        renderStats: () => { throw new Error("none"); },
        submittedWorkDone: () => null,
        environment: () => ({}),
    };
    const rec = new FrameRecorder(host, {read: () => settings, subscribe: (on) => { listeners.add(on); return () => listeners.delete(on); }});
    const phase = (i: number, step: number, at: number) => ({
        rafTime: at, start: at, prepareMs: 0.1, flushMs: 0, effectsMs: 0, renderMs: 1, listenersMs: 0,
        moving: true, dragHeld: true, width: 100, height: 100,
    });
    let at = 1000;
    for (let i = 0; i < 10; i++) rec.frame(phase(i, 33, (at += 33)));
    settings = {nativeEdgesShown: false, pixelRatioCap: 2};
    for (const on of listeners) on();
    for (let i = 0; i < 10; i++) rec.frame(phase(i, 16, (at += 16)));
    const r = rec.stop();
    assert.deepEqual(r.settings, {nativeEdgesShown: true, pixelRatioCap: 2});
    assert.equal(r.settingChanges?.length, 1);
    assert.deepEqual([r.settingChanges![0].key, r.settingChanges![0].from, r.settingChanges![0].to, r.settingChanges![0].frame], ["nativeEdgesShown", true, false, 10]);
    assert.equal(listeners.size, 0, "stopped: no longer listening");
    const [before, after] = r.segments!;
    assert.equal(before.change, "start");
    assert.equal(after.change, "nativeEdgesShown true → false");
    assert.equal(before.fps, 30.3);
    assert.equal(after.fps, 62.5, "the first frame after the change, timed from before it, is left out");
    assert.match(recordingSummary(r), /nativeEdgesShown true → false: 10 frames · 62\.5 fps/);
});

test("changes landing on the same frame start one segment", () => {
    const f = frames(6);
    const segs = settingSegments(f, [
        {at: 0, frame: 3, key: "a", from: 1, to: 2},
        {at: 0, frame: 3, key: "b", from: false, to: true},
    ]);
    assert.deepEqual(segs.map((s) => [s.from, s.to, s.change]), [[0, 3, "start"], [3, 6, "a 1 → 2; b false → true"]]);
});
test("a frame that comes late after one that made the targets again is put down to them", () => {
    // Its cost shows in the interval of the frame after it, on this thread or on the GPU ...
    for (const [cost, ms] of [["gpuMs", 40], ["renderMs", 25], ["gpuMs", 4]] as const) {
        const fs = frames(120);
        Object.assign(fs[59], {samples: 1, targetsRemade: "move", [cost]: ms});
        delay(fs, 60, 30);
        const [slow] = analyze(fs, []).slow;
        assert.deepEqual([slow.index, slow.cause], [60, "targets made again"], `${cost} ${ms}`);
        assert.match(slow.detail, /frame #59 went to 1 sample: render/);
    }
    // ... and with two frames queued, in that of the frame after the next: both wait for the GPU.
    const fs = frames(120);
    Object.assign(fs[58], {samples: 4, targetsRemade: "setting", gpuMs: 60});
    fs[59].gpuMs = 45;
    delay(fs, 60, 30);
    assert.deepEqual(analyze(fs, []).slow.map((s) => [s.index, s.cause]), [[60, "targets made again"]]);
});

test("targets made again are not blamed for what something else did", () => {
    const late = (change: (fs: RecordedFrame[]) => void, load?: MainThreadEntry) => {
        const fs = frames(120);
        Object.assign(fs[59], {samples: 1, targetsRemade: "move"});
        delay(fs, 60, 60);
        change(fs);
        return analyze(fs, load ? [load] : []).slow[0].cause;
    };
    assert.equal(late((fs) => (fs[60].heapMB = 150)), "gc");
    assert.equal(late((fs) => (fs[59].listenersMs = 50)), "listeners");
    assert.equal(late(() => {}, {kind: "load", name: "native:load a", start: 1990, durationMs: 60}), "load");
    // long after it
    const fs = frames(120);
    Object.assign(fs[30], {samples: 1, targetsRemade: "move", gpuMs: 40});
    fs[59].gpuMs = 40;
    delay(fs, 60, 30);
    assert.equal(analyze(fs, []).slow[0].cause, "gpu");
});

test("the frame that smooths a rested view waited for the rest: neither the browser nor the targets", () => {
    const fs = frames(120);
    Object.assign(fs[60], {samples: 4, targetsRemade: "rest", callbacks: 9});
    delay(fs, 60, 150);
    assert.equal(analyze(fs, []).slow[0].cause, "rest");
});

test("the report says the choice and the frames by samples, also for each stretch", () => {
    const fs = frames(30);
    fs.forEach((f, i) => (f.samples = i < 10 ? 4 : 1));
    const changes = [{at: 0, frame: 10, key: "nativeMsaa", from: "still", to: "off"}];
    const recording = {
        startedAt: "2026-12-18T10:00:00.000Z", durationMs: 500, environment: {}, settings: {nativeMsaa: "still"}, settingChanges: changes,
        segments: settingSegments(fs, changes), frames: fs, mainThread: [], analysis: analyze(fs, []),
    };
    const text = recordingSummary(recording);
    assert.match(text, /edge smoothing \(MSAA\) When still → Off · frames: 20 with 1 sample, 10 with 4/);
    assert.match(text, /#0-9 start:.* · 0 with 1 sample, 10 with 4/);
    assert.match(text, /#10-29 nativeMsaa still → off:.* · 20 with 1 sample, 0 with 4/);
});

test("a recording made before the samples were kept is reported and replayed as before", () => {
    const fs = frames(30).map((f, i) => ({...f, camera: [i, 0, 0, 0, 0, 0, 0, 0, 1, 45, 0]}));
    const changes = [{at: 0, frame: 10, key: "nativeMsaaWhileMoving", from: false, to: true}];
    const old = JSON.parse(JSON.stringify({
        startedAt: "2026-12-18T10:00:00.000Z", durationMs: 500, environment: {}, settings: {nativeMsaaWhileMoving: false}, settingChanges: changes,
        segments: settingSegments(fs, changes), frames: fs, mainThread: [], analysis: analyze(fs, []),
    }));
    const text = recordingSummary(old);
    assert.doesNotMatch(text, /edge smoothing|with 1 sample|undefined/);
    assert.match(text, /nativeMsaaWhileMoving false → true: 20 frames/);
    assert.equal(cameraPath(old.frames).length, 30);
});
