// The three.js-free viewport draws on demand: a frame is asked for when something changed, however
// many things changed it is one frame, and once nothing changes no frame is asked for at all. What a
// frame costs on this side does not grow with the scene: per-object state is uploaded when it
// changed, not per frame. Counted over a stand-in renderer, with the animation frames and the clock
// in the test's hands.
import assert from "node:assert/strict";
import {after, test} from "node:test";

const g = globalThis as unknown as Record<string, unknown>;
const pending = new Map<number, (t: number) => void>();
let nextId = 1;
let requested = 0;
g.requestAnimationFrame = (cb: (t: number) => void) => {
    requested++;
    pending.set(nextId, cb);
    return nextId++;
};
g.cancelAnimationFrame = (id: number) => void pending.delete(id);

// The scene's clock: how long it keeps the loop alive after a frame is measured on it.
const realNow = performance.now;
let clock = 1000;
performance.now = () => clock;
after(() => void (performance.now = realNow));

await import("../fixtures/panelRealm");
const {nativeSceneStandIn} = await import("../fixtures/nativeSceneStandIn");
const {objectKey} = await import("@/viewport/native/nativeScene");

const BOX = [-5, -5, 0, 5, 5, 3];
const bytes = new Uint8Array(8);
const OBJECTS_PER_MODEL = 20;

/** Run the animation frames asked for so far, `ms` later; how many there were. */
function frame(ms = 16): number {
    clock += ms;
    const due = [...pending.values()];
    pending.clear();
    for (const cb of due) cb(clock);
    return due.length;
}

/** Run frames until none is asked for: past what was dirty and past the linger after a draw. */
function settle(): void {
    for (let i = 0; i < 20 && pending.size; i++) frame(1000);
    assert.equal(pending.size, 0, "the loop never came to rest");
}

function sceneOf(models: number) {
    const stand = nativeSceneStandIn(BOX, {objectsPerModel: OBJECTS_PER_MODEL});
    for (let i = 0; i < models; i++) stand.scene.load(bytes, `m${i}`, {add: i > 0, sourceName: `source ${i}`});
    settle();
    return stand;
}

const total = (calls: Record<string, number>) => Object.values(calls).reduce((a, b) => a + b, 0);

test("with nothing changed no frame is asked for and nothing is drawn, whatever is read", () => {
    const {scene, calls} = sceneOf(3);
    const drawn = calls.render;
    const asked = requested;
    assert.ok(drawn > 0, "the loads were drawn");
    // Reading the scene is not a reason to draw it.
    void scene.objects.length;
    void scene.objectCount;
    void scene.modelBounds;
    void scene.isSelected(objectKey("m0", "o1"));
    void scene.viewPose();
    void scene.selectedObjects();
    void scene.drawnObjectsWhere(() => true);
    scene.flushStates();
    assert.equal(requested, asked, "a frame was asked for with nothing to draw");
    assert.equal(frame(1000), 0);
    assert.equal(calls.render, drawn);
});

test("many changes in one task are one frame, and the loop rests again after it", () => {
    const {scene, calls} = sceneOf(3);
    const drawn = calls.render;
    const asked = requested;
    for (let i = 0; i < 50; i++) scene.invalidate();
    scene.orbitBy(0.1, 0);
    scene.panBy(0.1, 0);
    scene.setHidden(objectKey("m1", "o1"), true);
    scene.select(objectKey("m2", "o2"));
    scene.load(bytes, "m3", {add: true, sourceName: "source 3"});
    assert.equal(requested, asked + 1, "each change asked for a frame of its own");
    assert.equal(frame(), 1);
    assert.equal(calls.render, drawn + 1);
    // It lingers for a moment (a frame stays requested, nothing is drawn), then stops asking.
    settle();
    assert.equal(calls.render, drawn + 1, "a frame was drawn with nothing changed");
    const rested = requested;
    assert.equal(frame(1000), 0);
    assert.equal(requested, rested);
});

test("a frame that only moves the camera costs the same in a scene four times the size", () => {
    const cameraFrame = (models: number) => {
        const {scene, calls, tableReads} = sceneOf(models);
        const before = {...calls};
        tableReads.n = 0;
        scene.orbitBy(0.1, 0.05);
        assert.equal(frame(), 1);
        const during: Record<string, number> = {};
        for (const [name, n] of Object.entries(calls)) if (n !== (before[name] ?? 0)) during[name] = n - (before[name] ?? 0);
        return {during, reads: tableReads.n};
    };
    const small = cameraFrame(4);
    const large = cameraFrame(16);
    assert.equal(small.during.render, 1);
    assert.deepEqual(large.during, small.during, "what the renderer is asked per frame grew with the scene");
    assert.equal(small.during.setSegmentStates, undefined, "segment states are uploaded when they change, not per frame");
    assert.equal(large.reads, 0, "a frame walked the scene's object tables");
});

test("a change of state is one pass over the instances, in the frame it is drawn in", () => {
    const {scene, calls} = sceneOf(4);
    const before = calls.setSegmentStates ?? 0;
    const callsBefore = total(calls);
    for (let i = 1; i <= 10; i++) scene.setHidden(objectKey("m0", `o${i}`), true);
    for (let i = 1; i <= 10; i++) scene.select(objectKey("m1", `o${i}`), true);
    assert.equal(total(calls), callsBefore, "the renderer was told before the frame");
    assert.equal(frame(), 1);
    assert.equal((calls.setSegmentStates ?? 0) - before, 4, "one upload per instance for twenty changes");
});
