// Section caps switched on or off while the camera moves. The renderer makes its targets again for the
// caps' depth format only on an antialiased frame; a single-sampled one, as a moving view is drawn, keeps
// the old depth target and is rejected by WebGPU.
import assert from "node:assert/strict";
import {test} from "node:test";

const {NativeScene} = await import("@/viewport/native/nativeScene");

interface Frames {
    samples: number;
    capped: boolean;
    remakeTargets: boolean;
    applySampleCount(now: number): void;
    setSectionPlanes: (typeof NativeScene)["prototype"]["setSectionPlanes"];
}

function scene() {
    let x = 0;
    const heap = new Float32Array(1024);
    const s = Object.assign(Object.create(NativeScene.prototype), {
        renderer: {setSampleCount: () => {}, setSectionCaps: () => {}, setSectionCapColor: () => {}, setClipPlanes: () => {}},
        module: {HEAPF32: heap},
        stageScratch: () => 0,
        invalidate: () => {},
        cameraSample: () => [x++], // another place on every frame: always moving
        lastCamera: [],
        lastCameraMove: 0,
        samples: 4,
        settleTimer: 1,
        capped: false,
        remakeTargets: false,
    });
    return s as Frames;
}
const PLANE = [{normal: [1, 0, 0] as [number, number, number], constant: 0}];

test("the first frame after caps are switched is antialiased, the moving ones after it are not", () => {
    const s = scene();
    const frame = (now: number) => (s.applySampleCount(now), s.samples);
    assert.equal(frame(0), 1);
    s.setSectionPlanes(PLANE);
    assert.deepEqual([frame(16), frame(32)], [4, 1]);
    s.setSectionPlanes([{...PLANE[0], constant: 1}]); // a plane moved: the depth format stays
    assert.equal(frame(48), 1);
    s.setSectionPlanes([]);
    assert.deepEqual([frame(64), frame(80)], [4, 1]);
});
