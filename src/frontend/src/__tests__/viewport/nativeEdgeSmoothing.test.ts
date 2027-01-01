// The three choices of edge smoothing on the three.js-free viewport: which frames have 1 and which 4 samples a
// pixel, that a view at rest stays at rest, and that a change made while nothing can be drawn is not lost.
// Counted over a stand-in renderer, with the animation frames, the clock and the timers in the test's hands.
import assert from "node:assert/strict";
import {after, beforeEach, test} from "node:test";
import type {NativeScene} from "@/viewport/native/nativeScene";

const g = globalThis as unknown as Record<string, unknown>;
const pending = new Map<number, (t: number) => void>();
let nextId = 1;
g.requestAnimationFrame = (cb: (t: number) => void) => (pending.set(nextId, cb), nextId++);
g.cancelAnimationFrame = (id: number) => void pending.delete(id);

const realNow = performance.now, realSet = globalThis.setTimeout, realClear = globalThis.clearTimeout;
let clock = 1000;
const timers = new Map<number, {at: number; run: () => void}>();

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {usePerfStore} = await import("@/state/perfStore");
const {createNativeMeasurer} = await import("@/viewport/native/nativeMeasurer");

performance.now = () => clock;
g.setTimeout = (run: () => void, ms = 0) => (timers.set(nextId, {at: clock + ms, run}), nextId++);
g.clearTimeout = (id: number) => void timers.delete(id);
after(() => {
    performance.now = realNow;
    globalThis.setTimeout = realSet;
    globalThis.clearTimeout = realClear;
});

const FRAME_MS = 16;
type Msaa = ReturnType<typeof usePerfStore.getState>["nativeMsaa"];
const choose = (v: Msaa) => usePerfStore.getState().setNativeMsaa(v);

/** Let `ms` pass: the timers and animation frames due in it run. */
function pass(ms: number): void {
    for (const end = clock + ms; clock < end; ) {
        clock += FRAME_MS;
        for (const [id, t] of [...timers]) if (t.at <= clock && timers.delete(id)) t.run();
        const due = [...pending.values()];
        pending.clear();
        for (const cb of due) cb(clock);
    }
}

/** A view of one model with its camera in the test's hands. `frames`: samples and reason of each one drawn. */
function view(choice: Msaa) {
    choose(choice);
    const {scene, calls} = nativeSceneStandIn([-1, -1, -1, 1, 1, 1]);
    let x = 0;
    const inner = scene as unknown as {cameraSample: () => number[]; recorder: unknown};
    inner.cameraSample = () => [x];
    const frames: {samples: number; targetsRemade?: string}[] = [];
    inner.recorder = {frame: (f: {samples: number; targetsRemade?: string}) => frames.push({samples: f.samples, ...(f.targetsRemade ? {targetsRemade: f.targetsRemade} : {})})};
    scene.load(new Uint8Array(8), "m");
    pass(1500);
    frames.length = 0;
    return {
        scene, calls, frames,
        move: (n: number) => {
            for (let i = 0; i < n; i++) {
                x++;
                scene.invalidate();
                pass(FRAME_MS);
            }
        },
        take: () => frames.splice(0),
    };
}

beforeEach(() => {
    pending.clear();
    timers.clear();
});

test("when still: 4 at rest, 1 while moving, and one smoothed frame once the camera has rested", () => {
    const v = view("still");
    assert.equal(v.scene.frameSamples, 4);
    v.move(3);
    assert.deepEqual(v.take(), [{samples: 1, targetsRemade: "move"}, {samples: 1}, {samples: 1}]);
    pass(2000);
    const settling = v.take();
    assert.deepEqual(settling.at(-1), {samples: 4, targetsRemade: "rest"});
    assert.ok(settling.slice(0, -1).every((f) => f.samples === 1 && !f.targetsRemade));
    pass(2000);
    assert.deepEqual(v.take(), [], "at rest");
});

test("always: 4 in every frame, and none after the last move", () => {
    const v = view("always");
    v.move(3);
    pass(2000);
    assert.deepEqual(v.take(), [{samples: 4}, {samples: 4}, {samples: 4}]);
    assert.equal(v.calls.setSampleCount, undefined);
});

test("off: 1 in every frame, and a view at rest draws nothing", () => {
    const v = view("off");
    pass(3000);
    assert.deepEqual(v.take(), []);
    v.move(3);
    assert.equal(v.take().length, 3);
    pass(3000);
    assert.deepEqual(v.take(), [], "a frame was drawn with nothing changed");
    assert.equal(timers.size, 0);
    v.scene.invalidate();
    pass(3000);
    assert.deepEqual(v.take(), [{samples: 1}], "one change is one frame");
});

test("a change at rest is drawn at once, marked as the setting's; one frame each", () => {
    const v = view("still");
    choose("off");
    pass(1000);
    assert.deepEqual(v.take(), [{samples: 1, targetsRemade: "setting"}]);
    choose("always");
    pass(1000);
    assert.deepEqual(v.take(), [{samples: 4, targetsRemade: "setting"}]);
    choose("still");
    pass(1000);
    assert.deepEqual(v.take(), [{samples: 4}]);
});

test("switched off on the move, the frame that was to smooth the view does not come", () => {
    const v = view("still");
    v.move(2);
    choose("off");
    pass(FRAME_MS);
    v.take();
    pass(2000);
    assert.deepEqual(v.take(), []);
});

test("section caps switched with smoothing off stay at 1 sample, at rest and moving", () => {
    const v = view("off");
    const plane = [{normal: [1, 0, 0] as const, constant: 0}];
    for (const caps of [true, false]) {
        v.scene.setSectionPlanes(plane, null, caps);
        pass(1000);
        assert.deepEqual(v.take(), [{samples: 1}]);
        v.scene.setSectionPlanes(plane, null, !caps);
        v.move(1);
        assert.deepEqual(v.take(), [{samples: 1}]);
        pass(1000);
        v.take();
    }
});

test("a change while the view is paused is drawn when the pause ends", () => {
    const v = view("still");
    v.scene.paused = true;
    choose("off");
    pass(1000);
    assert.deepEqual(v.take(), []);
    v.scene.paused = false;
    pass(1000);
    assert.deepEqual(v.take(), [{samples: 1, targetsRemade: "setting"}]);
});

test("a picture taken of a paused view has the samples chosen meanwhile", () => {
    const v = view("still");
    v.scene.paused = true;
    choose("off");
    const ctx = {drawImage: () => {}} as unknown as CanvasRenderingContext2D;
    assert.equal(v.scene.captureInto(ctx, 10, 10), true);
    assert.equal(v.scene.frameSamples, 1);
});

test("a change before the view exists, and one for two views side by side, reach every view", () => {
    const first = view("off"), second = view("off");
    first.scene.invalidate();
    pass(1000);
    assert.equal(first.scene.frameSamples, 1);
    assert.equal(second.scene.frameSamples, 1);
    choose("always");
    pass(1000);
    assert.equal(first.scene.frameSamples, 4);
    assert.equal(second.scene.frameSamples, 4);
});

/** A measurement of `v`'s frames, and the samples the renderer really has: it is asked beside the scene. */
function measured(v: ReturnType<typeof view>) {
    const {renderer} = v.scene.drawingParts();
    const has = {samples: v.scene.frameSamples};
    renderer.setSampleCount = (n: number) => void (has.samples = n);
    return {has, m: createNativeMeasurer(v.scene)};
}
const RESTING = {off: 1, still: 4, always: 4} as const;
const MOVING = {off: 1, still: 1, always: 4} as const;
const CHOICES = ["off", "still", "always"] as const;

test("a measurement says the samples of the choice, moving and at rest, and draws with those of a moving camera", () => {
    for (const choice of CHOICES) {
        const {has, m} = measured(view(choice));
        assert.deepEqual(m.samples(), {moving: MOVING[choice], resting: RESTING[choice]}, choice);
        m.hold();
        assert.equal(has.samples, MOVING[choice], choice);
        // The comparison is offered with every choice: 1 with 4, or with "always" 4 with 4.
        assert.ok(m.variants.includes("four-samples"), choice);
        const undo = m.apply("four-samples");
        assert.equal(has.samples, 4, choice);
        undo();
        assert.equal(has.samples, MOVING[choice], choice);
        m.dispose();
    }
});

test("a renderer that can't change its samples has 4, whatever is chosen, and no comparison", () => {
    for (const choice of CHOICES) {
        choose(choice);
        const scene = {drawingParts: () => ({renderer: {}, canvas: {}}), cameraSample: () => [], elements: {}} as unknown as NativeScene;
        const m = createNativeMeasurer(scene);
        assert.deepEqual(m.samples(), {moving: 4, resting: 4}, choice);
        assert.ok(!m.variants.includes("four-samples"));
    }
});

test("after a measurement, whole or given up half way, the view has the samples of the setting, also of one changed meanwhile", () => {
    const ctx = {drawImage: () => {}} as unknown as CanvasRenderingContext2D;
    for (const before of CHOICES) for (const now of CHOICES) for (const half of [false, true]) for (const picture of [false, true]) {
        const what = `${before} to ${now}${half ? ", half way" : ""}${picture ? ", a picture taken" : ""}`;
        const v = view(before);
        const {has, m} = measured(v);
        m.hold();
        m.frame();
        const undo = m.apply("four-samples");
        choose(now);
        if (picture) v.scene.captureInto(ctx, 10, 10);
        if (!half) undo();
        m.dispose();
        pass(2000);
        assert.equal(has.samples, RESTING[now], what);
        assert.equal(v.scene.frameSamples, has.samples, `${what}: the scene and the renderer agree`);
        v.take();
        pass(2000);
        assert.deepEqual(v.take(), [], `${what}: at rest`);
    }
});

test("a view that was to be smoothed when a measurement began is not drawn by it, and is smoothed afterwards", () => {
    const v = view("still");
    v.move(2);
    const {has, m} = measured(v);
    v.take();
    m.hold();
    pass(2000); // the settle timer is long due
    assert.deepEqual(v.take(), [], "drawn while it was measured");
    assert.equal(has.samples, 1);
    m.dispose();
    pass(2000);
    assert.equal(has.samples, 4);
    assert.equal(v.take().at(-1)?.samples, 4);
});
