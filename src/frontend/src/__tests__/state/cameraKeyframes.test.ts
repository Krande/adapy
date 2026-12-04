// A camera's keyframes: how the shot between keys is worked out for each interpolation, the edits a
// timeline makes (insert or update, delete, retime, paste), the thinning of a recording into keys,
// and the JSON a camera path is saved as.
import assert from "node:assert/strict";
import {test} from "node:test";

import {
    CAMERA_PATH_FORMAT,
    cameraPathDoc,
    copyKeys,
    easeInOut,
    keyAt,
    mergeRecording,
    nextKeyTime,
    parseCameraPath,
    pasteKeys,
    pathSegments,
    removeKeys,
    retimeKeys,
    sampleCameraKeys,
    setInterpolation,
    simplifySamples,
    upsertKey,
    type CameraKeyframe,
    type CameraSample,
    type CameraShot,
    type KeyInterpolation,
} from "@/state/animation/cameraKeyframes";

const shot = (x: number, fov = 50): CameraShot => ({position: [x, 0, 0], target: [x, 10, 0], fovDeg: fov});
const key = (id: string, t: number, x: number, interp: KeyInterpolation = "linear", fov = 50): CameraKeyframe => ({id, t, shot: shot(x, fov), interp});
let n = 0;
const makeId = () => `n${++n}`;
const near = (a: number, b: number, eps = 1e-9) => assert.ok(Math.abs(a - b) <= eps, `${a} ≈ ${b}`);

test("no keys: no shot; before the first and after the last key, theirs", () => {
    assert.equal(sampleCameraKeys([], 1), null);
    const keys = [key("a", 1, 0), key("b", 3, 10)];
    assert.deepEqual(sampleCameraKeys(keys, 0), shot(0));
    assert.deepEqual(sampleCameraKeys(keys, 9), shot(10));
});

test("linear goes at an even speed; constant holds until the next key", () => {
    const keys = [key("a", 0, 0, "linear", 40), key("b", 2, 10, "linear", 60)];
    const s = sampleCameraKeys(keys, 0.5)!;
    near(s.position[0], 2.5);
    near(s.target[1], 10);
    near(s.fovDeg, 45);
    const held = sampleCameraKeys([key("a", 0, 0, "constant"), key("b", 2, 10)], 1.999)!;
    assert.equal(held.position[0], 0, "a cut: held until the next key");
    assert.equal(sampleCameraKeys([key("a", 0, 0, "constant"), key("b", 2, 10)], 2)!.position[0], 10);
});

test("ease starts and stops gently, through the middle at half way", () => {
    near(easeInOut(0), 0);
    near(easeInOut(0.5), 0.5);
    near(easeInOut(1), 1);
    const keys = [key("a", 0, 0, "ease"), key("b", 1, 10)];
    assert.ok(sampleCameraKeys(keys, 0.1)!.position[0] < 1, "slower than linear at the start");
    near(sampleCameraKeys(keys, 0.5)!.position[0], 5);
    assert.ok(sampleCameraKeys(keys, 0.9)!.position[0] > 9, "and slower at the end");
});

test("smooth passes through every key, with no corner at a key between two", () => {
    const keys = [key("a", 0, 0, "smooth"), key("b", 1, 10, "smooth"), key("c", 2, 0, "smooth")];
    near(sampleCameraKeys(keys, 0)!.position[0], 0);
    near(sampleCameraKeys(keys, 1)!.position[0], 10);
    near(sampleCameraKeys(keys, 2)!.position[0], 0);
    // The slope just before and just after the middle key agree (C1).
    const h = 1e-4;
    const x = (t: number) => sampleCameraKeys(keys, t)!.position[0];
    const before = (x(1) - x(1 - h)) / h;
    const after = (x(1 + h) - x(1)) / h;
    near(before, after, 1e-2);
    // Straight keys stay straight: an even spacing interpolates linearly.
    const line = [key("a", 0, 0, "smooth"), key("b", 1, 1, "smooth"), key("c", 2, 2, "smooth")];
    near(sampleCameraKeys(line, 0.5)!.position[0], 0.5, 1e-9);
});

test("sampling into a shot given does not allocate one", () => {
    const out: CameraShot = {position: [0, 0, 0], target: [0, 0, 0], fovDeg: 1};
    const got = sampleCameraKeys([key("a", 0, 0), key("b", 1, 4)], 0.25, out);
    assert.equal(got, out);
    near(out.position[0], 1);
});

test("a key at a moment is updated in place; elsewhere one is added in time order", () => {
    let keys = [key("a", 0, 0), key("b", 2, 2)];
    keys = upsertKey(keys, 1, shot(7), {id: "c", interp: "ease"});
    assert.deepEqual(keys.map((k) => k.id), ["a", "c", "b"]);
    assert.equal(keys[1].interp, "ease");
    keys = upsertKey(keys, 1.00001, shot(9), {id: "d", interp: "linear"});
    assert.deepEqual(keys.map((k) => k.id), ["a", "c", "b"], "the same moment: updated, not added");
    assert.equal(keys[1].shot.position[0], 9);
    assert.equal(keyAt(keys, 2)?.id, "b");
    assert.equal(keyAt(keys, 2.5), null);
});

test("delete, set interpolation and next / previous key", () => {
    const keys = [key("a", 0, 0), key("b", 1, 1), key("c", 2, 2)];
    assert.deepEqual(removeKeys(keys, ["b"]).map((k) => k.id), ["a", "c"]);
    const set = setInterpolation(keys, ["a", "c"], "constant");
    assert.deepEqual(set.map((k) => k.interp), ["constant", "linear", "constant"]);
    assert.equal(set[1], keys[1], "an unchanged key is the same object");
    assert.equal(nextKeyTime(keys, 0.5, 1), 1);
    assert.equal(nextKeyTime(keys, 1, 1), 2);
    assert.equal(nextKeyTime(keys, 1, -1), 0);
    assert.equal(nextKeyTime(keys, 2, 1), null);
});

test("retiming keeps one key per moment: a moved key replaces the one it lands on", () => {
    const keys = [key("a", 0, 0), key("b", 1, 1), key("c", 2, 2)];
    const moved = retimeKeys(keys, new Map([["a", 3]]));
    assert.deepEqual(moved.map((k) => [k.id, k.t]), [["b", 1], ["c", 2], ["a", 3]]);
    const onto = retimeKeys(keys, new Map([["a", 1]]));
    assert.deepEqual(onto.map((k) => k.id), ["a", "c"], "b was where a landed");
    assert.equal(retimeKeys(keys, new Map([["b", -4]]))[0].t, 0, "never before 0");
});

test("copy and paste keep the keys' spacing from the paste time on", () => {
    const keys = [key("a", 1, 0, "smooth"), key("b", 1.5, 1), key("c", 4, 2)];
    const copied = copyKeys(keys, ["a", "b"])!;
    assert.deepEqual(copied.keys.map((k) => k.dt), [0, 0.5]);
    const pasted = pasteKeys(keys, copied, 4, makeId);
    assert.deepEqual(pasted.map((k) => k.t), [1, 1.5, 4, 4.5]);
    assert.equal(pasted[2].interp, "smooth", "the key at 4 was replaced by the pasted one");
    assert.equal(copyKeys(keys, ["zzz"]), null);
});

test("a recording is thinned to the samples a straight run cannot follow", () => {
    // A straight move at even speed, then a turn: the corner is kept, the straight samples are not.
    const samples: CameraSample[] = [];
    for (let i = 0; i <= 10; i++) samples.push({t: i / 10, shot: shot(i)});
    for (let i = 1; i <= 10; i++) samples.push({t: 1 + i / 10, shot: {position: [10, i, 0], target: [10, 10 + i, 0], fovDeg: 50}});
    const kept = simplifySamples(samples, 0.01);
    assert.deepEqual(kept, [0, 10, 20]);
    assert.equal(simplifySamples(samples, 0).length, 3, "no repeats or straight runs at a tolerance of 0 either");
    assert.deepEqual(simplifySamples(samples.slice(0, 2), 1), [0, 1]);
    // A wiggle bigger than the tolerance is kept.
    const wiggle = [{t: 0, shot: shot(0)}, {t: 1, shot: shot(0.5)}, {t: 2, shot: shot(0)}];
    assert.deepEqual(simplifySamples(wiggle, 0.1), [0, 1, 2]);
    assert.deepEqual(simplifySamples(wiggle, 1), [0, 2]);
});

test("a recording replaces the keys in its span and keeps the rest", () => {
    const keys = [key("before", 0, -1), key("inside", 1.5, 99), key("after", 5, 5)];
    const samples: CameraSample[] = [1, 1.5, 2].map((t) => ({t, shot: shot(t * 2)}));
    const merged = mergeRecording(keys, samples, 0.001, makeId);
    assert.deepEqual(merged.map((k) => k.t), [0, 1, 2, 5]);
    assert.ok(!merged.some((k) => k.id === "inside"));
    assert.ok(merged.filter((k) => k.t >= 1 && k.t <= 2).every((k) => k.interp === "linear"));
});

test("the camera's path is drawn as segments through its positions", () => {
    assert.equal(pathSegments([key("a", 0, 0)]).length, 0);
    const segs = pathSegments([key("a", 0, 0), key("b", 1, 10)], 5);
    assert.equal(segs.length, 4 * 6);
    assert.equal(segs[0], 0);
    assert.equal(segs[segs.length - 3], 10);
});

test("a camera path survives JSON, and a bad one says what is wrong", () => {
    const keys = [key("a", 0, 0, "ease", 35), key("b", 2, 4, "smooth")];
    const text = JSON.stringify(cameraPathDoc("Fly-by", shot(0), keys));
    const back = parseCameraPath(text, makeId);
    assert.equal(back.name, "Fly-by");
    assert.deepEqual(back.keys.map((k) => [k.t, k.interp, k.shot.fovDeg, k.shot.position[0]]), [[0, "ease", 35, 0], [2, "smooth", 50, 4]]);
    assert.notEqual(back.keys[0].id, "a", "new ids");
    assert.throws(() => parseCameraPath("{", makeId), /not JSON/);
    assert.throws(() => parseCameraPath(JSON.stringify({format: "x", keys: []}), makeId), /Not a camera path/);
    assert.throws(() => parseCameraPath(JSON.stringify({format: CAMERA_PATH_FORMAT, keys: [{t: 1, position: [0, 0], target: [0, 0, 0]}]}), makeId), /position/);
    assert.throws(() => parseCameraPath(JSON.stringify({format: CAMERA_PATH_FORMAT, keys: []}), makeId), /shot/);
    const fov = parseCameraPath(JSON.stringify({format: CAMERA_PATH_FORMAT, keys: [{t: 0, position: [0, 0, 0], target: [1, 0, 0], fovDeg: 999, interp: "??"}]}), makeId);
    assert.equal(fov.keys[0].shot.fovDeg, 170, "a field of view kept sane");
    assert.equal(fov.keys[0].interp, "smooth");
});
