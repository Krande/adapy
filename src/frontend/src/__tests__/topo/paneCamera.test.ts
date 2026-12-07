// The partition panes' geometry: overlays drawn where the pane draws its model (a non-zero offset),
// and one camera across the WebGPU windows without a feedback loop.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { linkCameras, offsetMatrix, paneOffset } from "@/utils/partition/paneCamera";
import { dragSplitter, equalSizes, loadPaneLayout, MIN_PANE, normaliseSizes, PANE_SIZES_KEY, savePaneLayout } from "@/utils/partition/paneSizes";
import type { ViewportCameraPose } from "@/viewport/api/viewportApi";
import { rolledUpAxis, rollOf } from "@/utils/camera/roll";
import { nativeViewPose, WORLD_UP } from "@/viewport/native/viewPose";

/** Project a model point through a pane: world = model + offset (the overlay's matrix), then a
 *  pinhole camera looking down -z from above the pane's own target. */
function project(model: readonly number[], matrix: readonly number[], target: readonly number[]): [number, number] {
  const w = [0, 1, 2].map((k) => matrix[k] * model[0] + matrix[4 + k] * model[1] + matrix[8 + k] * model[2] + matrix[12 + k]);
  return [400 + (w[0] - target[0]) * 100, 300 - (w[1] - target[1]) * 100];
}

describe("overlays sit on the geometry", () => {
  it("a pane with a non-zero offset: overlay and model project to the same pixel", () => {
    const sceneOffset = [-12.5, 4, 7] as const;
    for (const shift of [0, 3.75]) {
      const off = paneOffset(sceneOffset, shift);
      // Where the viewport draws a model vertex: model + its offset.
      const vertex = [1.25, -0.5, 2];
      const drawn = [vertex[0] + sceneOffset[0] + shift, vertex[1] + sceneOffset[1], vertex[2] + sceneOffset[2]];
      const target = [drawn[0] - 0.3, drawn[1] + 0.2, 0];
      const viaOverlay = project(vertex, offsetMatrix(off), target);
      const viaModel = project(drawn, offsetMatrix([0, 0, 0]), target);
      assert.deepEqual(viaOverlay.map((v) => +v.toFixed(9)), viaModel.map((v) => +v.toFixed(9)));
    }
    assert.deepEqual(paneOffset(null), [0, 0, 0]);
  });
});

/** A fake viewport whose camera change fires on its own setCameraPose (at once, or later). */
function fakeApi(async: boolean) {
  let pose: ViewportCameraPose = { eye: [0, -10, 0], target: [0, 0, 0], up: [0, 0, 1], fovDeg: 40 };
  const listeners = new Set<() => void>();
  const pending: (() => void)[] = [];
  let sets = 0;
  const fire = () => (async ? pending.push(() => listeners.forEach((l) => l())) : listeners.forEach((l) => l()));
  return {
    api: {
      cameraPose: () => pose,
      setCameraPose: (eye: readonly number[], target: readonly number[], roll = 0) => {
        sets++;
        // As the native scene: world up turned about the view by the roll (not squared to the view).
        const up = rolledUpAxis(eye, target, [0, 0, 1], roll);
        pose = { ...pose, eye: [eye[0], eye[1], eye[2]], target: [target[0], target[1], target[2]], up: [up[0], up[1], up[2]] };
        fire();
      },
      setCameraFov: () => {},
      onCameraChange: (l: () => void) => {
        listeners.add(l);
        return () => void listeners.delete(l);
      },
    },
    /** The user drags: the camera moves and the change is announced. */
    drag(eye: [number, number, number]) {
      pose = { ...pose, eye };
      listeners.forEach((l) => l());
    },
    /** The user rolls the view (a 3D mouse's roll axis): only the up vector changes. */
    roll(up: [number, number, number]) {
      pose = { ...pose, up };
      listeners.forEach((l) => l());
    },
    flush() {
      while (pending.length) pending.shift()!();
    },
    get sets() {
      return sets;
    },
    get pose() {
      return pose;
    },
  };
}

describe("one camera across the windows", () => {
  for (const async of [false, true]) {
    it(`a drag is copied once to each other window, never echoed back (${async ? "a frame later" : "at once"})`, () => {
      const a = fakeApi(async);
      const b = fakeApi(async);
      const c = fakeApi(async);
      const unlink = linkCameras([a.api, b.api, c.api]);
      a.drag([3, -9, 2]);
      a.drag([4, -8, 2]); // the drag goes on before the copies' changes arrive
      for (let i = 0; i < 3; i++) [a, b, c].forEach((x) => x.flush());
      assert.equal(a.sets, 0, "the dragged window is never set back");
      assert.deepEqual(b.pose.eye, [4, -8, 2]);
      assert.deepEqual(c.pose.eye, [4, -8, 2]);
      assert.equal(b.sets, 2);
      assert.equal(c.sets, 2);
      // Then a drag in another window leads.
      c.drag([0, -5, 5]);
      for (let i = 0; i < 3; i++) [a, b, c].forEach((x) => x.flush());
      assert.deepEqual(a.pose.eye, [0, -5, 5]);
      assert.equal(c.sets, 2);
      unlink();
      a.drag([1, 1, 1]);
      assert.deepEqual(b.pose.eye, [0, -5, 5]);
    });
  }
});

describe("roll is part of the one camera", () => {
  for (const async of [false, true]) {
    it(`a roll in one window gives the others the same up, with no echo (${async ? "a frame later" : "at once"})`, () => {
      const [a, b, c] = [fakeApi(async), fakeApi(async), fakeApi(async)];
      const unlink = linkCameras([a.api, b.api, c.api]);
      // Looking along +y: up turned 30 degrees about the view.
      const t = Math.PI / 6;
      a.roll([-Math.sin(t), 0, Math.cos(t)]);
      for (let i = 0; i < 3; i++) [a, b, c].forEach((x) => x.flush());
      const want = rollOf(a.pose.eye, a.pose.target, a.pose.up);
      assert.ok(Math.abs(Math.abs(want) - t) < 1e-9);
      for (const x of [b, c]) {
        assert.ok(Math.abs(rollOf(x.pose.eye, x.pose.target, x.pose.up) - want) < 1e-9);
        for (let k = 0; k < 3; k++) assert.ok(Math.abs(x.pose.up[k] - a.pose.up[k]) < 1e-9, `up ${x.pose.up} vs ${a.pose.up}`);
        assert.equal(x.sets, 1);
      }
      assert.equal(a.sets, 0, "the rolled window is never set back");
      unlink();
    });
  }

  it("rollOf inverts rolledUpAxis", () => {
    for (const r of [0, 0.4, -1.2, 3]) {
      const eye = [3, -7, 2];
      const target = [0, 1, 0];
      assert.ok(Math.abs(rollOf(eye, target, rolledUpAxis(eye, target, [0, 0, 1], r)) - r) < 1e-9);
    }
  });
});

describe("resizable pane windows", () => {
  it("a splitter moves the two windows beside it, never below the minimum", () => {
    const s = equalSizes(3);
    const d = dragSplitter(s, 0, 0.2);
    assert.ok(Math.abs(d[0] - (1 / 3 + 0.2)) < 1e-12 && Math.abs(d[1] - (1 / 3 - 0.2)) < 1e-12);
    assert.equal(d[2], s[2]);
    const squeezed = dragSplitter(s, 1, 5);
    assert.ok(Math.abs(squeezed[2] - MIN_PANE) < 1e-12);
    assert.ok(Math.abs(squeezed.reduce((a, b) => a + b, 0) - 1) < 1e-12);
    assert.deepEqual(dragSplitter(s, 2, 0.1), s);
  });

  it("sizes are kept per user, and a bad stored value falls back to equal", () => {
    const mem = new Map<string, string>();
    const store = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => void mem.set(k, v) };
    savePaneLayout({ sizes: { "input,partition,mesh": [0.5, 0.3, 0.2] }, maximised: "partition" }, store);
    const back = loadPaneLayout(store);
    assert.deepEqual(back.sizes["input,partition,mesh"], [0.5, 0.3, 0.2]);
    assert.equal(back.maximised, "partition");
    mem.set(PANE_SIZES_KEY, "not json");
    assert.deepEqual(loadPaneLayout(store), { sizes: {}, maximised: null });
    assert.deepEqual(normaliseSizes([1, 1], 3), equalSizes(3));
    assert.deepEqual(normaliseSizes([2, 2], 2), [0.5, 0.5]);
    const throwing = { getItem: () => { throw new Error("blocked"); }, setItem: () => { throw new Error("blocked"); } };
    assert.deepEqual(loadPaneLayout(throwing), { sizes: {}, maximised: null });
    savePaneLayout({ sizes: {}, maximised: null }, throwing);
  });
});
describe("3D-mouse roll across the native panes", () => {
  /** A pane as the three.js-free viewport is: the renderer keeps eye, target and its camera's own up;
   *  `cameraPose` is NativeScene.viewPose (nativeViewPose) and `setCameraPose` rolls the world's up,
   *  as NativeScene.setCameraPose does; the change fires on every set. */
  function nativePane() {
    const cam = { eye: [0, -10, 2] as number[], target: [0, 0, 0] as number[], up: [0, 0, 1] as number[], fov: 40 };
    const listeners = new Set<() => void>();
    return {
      cam,
      cameraPose: () => nativeViewPose(cam),
      setCameraPose: (eye: readonly number[], target: readonly number[], roll: number) => {
        cam.eye = [...eye];
        cam.target = [...target];
        cam.up = [...rolledUpAxis(eye, target, WORLD_UP, roll)];
        listeners.forEach((f) => f());
      },
      setCameraFov: () => {},
      onCameraChange: (f: () => void) => (listeners.add(f), () => void listeners.delete(f)),
    };
  }

  it("a roll the 3D mouse writes on one pane reaches the others' cameras", () => {
    const panes = [nativePane(), nativePane(), nativePane()];
    const off = linkCameras(panes);
    // The pose driver: read the pose, write it back moved, with the roll it keeps (0.5 rad).
    const p = panes[0].cameraPose();
    panes[0].setCameraPose([1, -10, 3], p.target, 0.5);
    for (const pane of panes) {
      assert.ok(Math.abs(rollOf(pane.cam.eye, pane.cam.target, pane.cam.up) - 0.5) < 1e-9, `rolled: ${pane.cam.up}`);
      assert.ok(Math.abs((pane.cameraPose().roll ?? 0) - 0.5) < 1e-9);
      assert.deepEqual(pane.cam.eye, [1, -10, 3]);
    }
    // The pose still reports the world's up (what the 3D mouse turns about): no double roll.
    assert.deepEqual(panes[1].cameraPose().up, [0, 0, 1]);
    off();
  });
});
