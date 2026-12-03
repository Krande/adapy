// An animated sequence: recorded from channels and the view's camera, played back on the clock --
// a scrub to 0 is the start again, a seek anywhere puts back each channel's state at that time in the
// channels' order, a state that takes a while holds the clock until it is shown, and the document
// survives JSON.
import assert from "node:assert/strict";
import {beforeEach, test} from "node:test";

import {
    parseSequence,
    SEQUENCE_FORMAT,
    SequencePlayer,
    SequenceRecorder,
    sequenceAssetKey,
    sequenceAssets,
    sequenceKey,
    serialiseSequence,
    withSequenceAssets,
    stepIndexAt,
    valueAt,
    type AnimatedSequenceDoc,
} from "@/state/animation/animatedSequence";
import {registerSequenceChannel, resetSequenceChannels, type SequenceChannel} from "@/state/animation/sequenceChannels";
import type {CameraShot} from "@/state/animation/cameraKeyframes";
import {PlaybackClock} from "@/state/playbackClock";

/** A piece of state a channel records: a value, listeners, and a log of what was put back. */
function fakeState<T>(id: string, initial: T, order = 0, delayMs = 0, log?: string[]) {
    let value = initial;
    const listeners = new Set<() => void>();
    const applied: T[] = [];
    const channel: SequenceChannel<T> = {
        id,
        label: id,
        order,
        capture: () => value,
        subscribe: (cb) => {
            listeners.add(cb);
            return () => void listeners.delete(cb);
        },
        apply: (v) => {
            applied.push(v);
            log?.push(`${id} ${JSON.stringify(v)}`);
            value = v;
            if (delayMs) return new Promise<void>((r) => setTimeout(r, delayMs));
        },
    };
    return {
        channel,
        applied,
        get: () => value,
        set: (v: T) => {
            value = v;
            for (const l of listeners) l();
        },
    };
}

/** A recorder clock driven by hand, and display frames run by hand. */
function fakeTime() {
    let now = 0;
    const frames: (() => void)[] = [];
    let shot: CameraShot = {position: [0, 0, 0], target: [0, 1, 0], fovDeg: 50};
    return {
        deps: {
            now: () => now,
            onFrame: (f: () => void) => {
                frames.push(f);
                return () => void frames.splice(frames.indexOf(f), 1);
            },
            viewShot: () => shot,
        },
        /** Move on `seconds`, a display frame every 1/60 s, with the camera at `x(t)`. */
        run(seconds: number, x: (t: number) => number = () => 0) {
            const end = now + seconds * 1000;
            while (now < end) {
                now += 1000 / 60;
                shot = {position: [x(now / 1000), 0, 0], target: [x(now / 1000), 1, 0], fovDeg: 50};
                const due = frames.splice(0);
                for (const f of due) f();
            }
        },
        at: (ms: number) => void (now = ms),
    };
}

beforeEach(() => resetSequenceChannels());

test("a step is the last one at or before a time; before the first, the initial state", () => {
    const steps = [{t: 1, value: "a"}, {t: 2, value: "b"}];
    assert.equal(stepIndexAt(steps, 0.5), -1);
    assert.equal(stepIndexAt(steps, 1), 0);
    assert.equal(stepIndexAt(steps, 1.99), 0);
    assert.equal(stepIndexAt(steps, 5), 1);
    assert.equal(valueAt({label: "x", initial: "start", steps}, 0), "start");
    assert.equal(valueAt({label: "x", initial: "start", steps}, 3), "b");
});

test("recording: the initial state, a step per change (not per notification), and the camera fitted into keys", () => {
    const model = fakeState("model", {spaces: 0});
    const view = fakeState("view", "topology", 10);
    const time = fakeTime();
    const rec = new SequenceRecorder(time.deps, {name: "Demo", hz: 30, smoothing: 0.1, tolerance: 0.01}, [model.channel, view.channel]);
    time.run(1, (t) => t);
    model.set({spaces: 1});
    model.set({spaces: 1}); // the same state again: no step
    time.run(1, (t) => t);
    view.set("simulation");
    model.set({spaces: 2});
    time.run(0.5, (t) => t);
    const doc = rec.stop();
    assert.equal(doc.format, SEQUENCE_FORMAT);
    assert.ok(Math.abs(doc.duration - 2.5) < 0.05, `${doc.duration}`);
    assert.deepEqual(doc.channels.model.initial, {spaces: 0});
    assert.deepEqual(doc.channels.model.steps.map((s) => [Math.round(s.t * 10) / 10, s.value]), [[1, {spaces: 1}], [2, {spaces: 2}]]);
    assert.deepEqual(doc.channels.view.steps.map((s) => s.value), ["simulation"]);
    // A steady dolly along x: two keys are enough, and they follow it.
    assert.ok(doc.camera && doc.camera.keys.length >= 2 && doc.camera.keys.length <= 6, `${doc.camera?.keys.length} keys`);
    const last = doc.camera!.keys[doc.camera!.keys.length - 1];
    assert.ok(Math.abs(last.shot.position[0] - 2.5) < 0.05);
    // After the stop nothing more is recorded.
    model.set({spaces: 3});
    assert.equal(doc.channels.model.steps.length, 2);
});

function sequence(): AnimatedSequenceDoc {
    return {
        format: SEQUENCE_FORMAT,
        name: "Demo",
        createdAt: "2026-01-01T00:00:00.000Z",
        duration: 4,
        range: null,
        camera: {name: "cam", shot: {position: [0, 0, 0], target: [0, 1, 0], fovDeg: 50}, keys: []},
        channels: {
            model: {label: "Model", initial: {spaces: 0}, steps: [{t: 1, value: {spaces: 1}}, {t: 2, value: {spaces: 2}}]},
            view: {label: "View", initial: "topology", steps: [{t: 3, value: "simulation"}]},
        },
    };
}

function player(clock: PlaybackClock) {
    const log: string[] = [];
    const p = new SequencePlayer({
        clock,
        putCamera: (c) => (log.push(c ? `camera ${c.name}` : "camera off"), c ? "cam" : null),
        lookThrough: (id) => void log.push(`look ${id}`),
    });
    return {p, log};
}

test("playing: a seek puts back each channel's state there, in the channels' order; 0 is the start again", async () => {
    const order: string[] = [];
    const model = fakeState("model", {spaces: 9}, 0, 0, order);
    const view = fakeState("view", "result", 10, 0, order);
    registerSequenceChannel(view.channel);
    registerSequenceChannel(model.channel);
    const clock = new PlaybackClock();
    const {p, log} = player(clock);
    p.load(sequence());
    await p.settled();
    assert.deepEqual(log, ["camera cam", "look cam"]);
    assert.deepEqual(model.get(), {spaces: 0}, "loading shows the start");
    assert.equal(view.get(), "topology");
    assert.equal(clock.state().duration, 4);
    clock.seek(2.5);
    await p.settled();
    assert.deepEqual(model.get(), {spaces: 2});
    assert.equal(view.get(), "topology");
    clock.seek(3.5);
    await p.settled();
    assert.equal(view.get(), "simulation");
    assert.equal(model.applied.length, 2, "the model's state did not change from 2.5 to 3.5 s: not put back again");
    clock.seek(0);
    await p.settled();
    assert.deepEqual(model.get(), {spaces: 0}, "back to the start");
    assert.equal(view.get(), "topology");
    // The order: a jump that changes both puts the model back before the view.
    order.length = 0;
    clock.seek(4);
    await p.settled();
    assert.deepEqual(order, ['model {"spaces":2}', 'view "simulation"']);
    p.close();
    assert.equal(clock.state().tracks, 0);
    assert.deepEqual(log.slice(-2), ["look null", "camera off"]);
});

test("a state that takes a while holds the clock until it is shown, then the clock goes on", async () => {
    const slow = fakeState("model", {spaces: 9}, 0, 30);
    registerSequenceChannel(slow.channel);
    const clock = new PlaybackClock();
    const {p} = player(clock);
    p.load(sequence());
    await p.settled();
    clock.play();
    let now = 1000;
    clock.tick(now);
    // Play past the first step (1 s): the slow state holds the clock.
    for (let i = 0; i < 70; i++) clock.tick((now += 16));
    assert.equal(clock.state().playing, false, "held while the state is put back");
    await p.settled();
    assert.equal(clock.state().playing, true, "and going again once it is shown");
    assert.deepEqual(slow.get(), {spaces: 1});
});

test("a channel the sequence has but this app does not is reported and skipped", async () => {
    registerSequenceChannel(fakeState("model", {spaces: 0}).channel);
    const missing: string[][] = [];
    const clock = new PlaybackClock();
    const p = new SequencePlayer({clock, putCamera: () => null, lookThrough: () => {}, onMissing: (ids) => void missing.push(ids)});
    p.load(sequence());
    await p.settled();
    assert.deepEqual(missing, [["view"]]);
});

test("the document survives JSON; a bad one says what is wrong; its key in a scope", () => {
    const doc = sequence();
    assert.deepEqual(parseSequence(serialiseSequence(doc)), doc);
    assert.throws(() => parseSequence("{"), /not JSON/);
    assert.throws(() => parseSequence(JSON.stringify({format: "x"})), /Not an animated sequence/);
    assert.throws(() => parseSequence(JSON.stringify({format: SEQUENCE_FORMAT, duration: 1, channels: {a: {}}})), /no steps/);
    assert.equal(sequenceKey("Two-storey module / slide 4"), "animated-sequences/Two-storey-module-slide-4.sequence.json");
});

test("a sequence's stored files (compiled results) are listed once and renamed to the copies kept beside it", () => {
    registerSequenceChannel<{key: string | null}>({
        id: "result",
        label: "Result",
        capture: () => ({key: null}),
        subscribe: () => () => {},
        apply: () => {},
        assets: (v) => (v.key ? [v.key] : []),
        withAssets: (v, rename) => ({key: v.key ? rename(v.key) : null}),
    });
    const doc: AnimatedSequenceDoc = {
        ...sequence(),
        channels: {result: {label: "Result", initial: {key: null}, steps: [{t: 1, value: {key: "compiled/a/model.glb"}}, {t: 2, value: {key: "compiled/a/model.glb"}}, {t: 3, value: {key: "compiled/b/model.glb"}}]}},
    };
    assert.deepEqual(sequenceAssets(doc), ["compiled/a/model.glb", "compiled/b/model.glb"]);
    const a = sequenceAssetKey("Two-storey module", "compiled/a/model.glb");
    const b = sequenceAssetKey("Two-storey module", "compiled/b/model.glb");
    assert.equal(a, "animated-sequences/Two-storey-module.files/compiled_a_model.glb");
    assert.notEqual(a, b, "results named alike stay two files");
    const renamed = withSequenceAssets(doc, (k) => sequenceAssetKey(doc.name, k));
    assert.deepEqual(renamed.channels.result.steps.map((s) => (s.value as {key: string}).key), [
        "animated-sequences/Demo.files/compiled_a_model.glb",
        "animated-sequences/Demo.files/compiled_a_model.glb",
        "animated-sequences/Demo.files/compiled_b_model.glb",
    ]);
    assert.deepEqual(renamed.channels.result.initial, {key: null});
});
test("an edited sequence replaces the one on the clock where it is, and its steps are shown again", async () => {
    const model = fakeState("model", {spaces: 9});
    registerSequenceChannel(model.channel);
    const clock = new PlaybackClock();
    const {p} = player(clock);
    p.load(sequence());
    clock.seek(2.5);
    await p.settled();
    assert.deepEqual(model.get(), {spaces: 2});
    const edited = sequence();
    edited.channels.model.steps = [{t: 1, value: {spaces: 1}}, {t: 3, value: {spaces: 2}}];
    p.update(edited);
    await p.settled();
    assert.equal(clock.time(), 2.5, "the time stays");
    assert.deepEqual(model.get(), {spaces: 1}, "the state there from the edited steps");
});