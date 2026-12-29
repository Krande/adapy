// Section caps switched on or off while the camera moves: the renderer makes its targets again for the caps'
// depth format whatever the samples a pixel, so no frame of a moving view has to be an antialiased one.
import assert from "node:assert/strict";
import {test} from "node:test";

const {NativeScene} = await import("@/viewport/native/nativeScene");

interface Frames {
    samples: number;
    applySampleCount(now: number): void;
    setSectionPlanes: (typeof NativeScene)["prototype"]["setSectionPlanes"];
}

const PLANE = [{normal: [1, 0, 0] as [number, number, number], constant: 0}];

test("a moving view stays at one sample a pixel when caps are switched", () => {
    let x = 0;
    const caps: boolean[] = [];
    const s: Frames = Object.assign(Object.create(NativeScene.prototype), {
        renderer: {
            setSampleCount: () => {},
            setSectionCaps: (on: boolean) => caps.push(on),
            setSectionCapColor: () => {},
            setClipPlanes: () => {},
        },
        module: {HEAPF32: new Float32Array(1024)},
        stageScratch: () => 0,
        invalidate: () => {},
        cameraSample: () => [x++], // another place on every frame: always moving
        lastCamera: [],
        lastCameraMove: 0,
        samples: 4,
        settleTimer: 1,
    });
    const frame = (now: number) => (s.applySampleCount(now), s.samples);
    assert.equal(frame(0), 1);
    s.setSectionPlanes(PLANE);
    assert.equal(frame(16), 1);
    s.setSectionPlanes(PLANE, null, false);
    assert.equal(frame(32), 1);
    s.setSectionPlanes([]);
    assert.equal(frame(48), 1);
    assert.deepEqual(caps, [true, false, false]);
});
