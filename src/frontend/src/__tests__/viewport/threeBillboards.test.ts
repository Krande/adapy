// A "screen" sizing billboard has to reach its correct on-screen scale through a per-frame
// `onBeforeRender` hook (three.js has no other way to bake a view-dependent size into a sprite's
// matrix before it draws): see createThreeBillboardLayer's own header note. This guards the
// one-frame flash that fix cures: three.js computes `matrixWorld` for the whole scene BEFORE
// calling any object's `onBeforeRender`, so a freshly added sprite -- still at THREE.Object3D's
// default scale (1, 1, 1), about half the viewport tall for a screen-sized billboard -- drew at
// that huge size for the one frame between being added and its first `onBeforeRender` call.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

import { createThreeBillboardLayer } from "@/viewport/api/threeBillboards";
import type { Billboard } from "@/viewport/api/billboards";

const LAYER_NAME = "test-billboards";

function fakeCanvas(w = 32, h = 16): HTMLCanvasElement {
  return { width: w, height: h, getContext: () => null } as unknown as HTMLCanvasElement;
}

function screenBillboard(overrides: Partial<Billboard> = {}): Billboard {
  return {
    position: [1, 2, 3],
    image: { key: "k", draw: () => fakeCanvas() },
    height: 20,
    sizing: "screen",
    ...overrides,
  };
}

/** A renderer/camera just real enough for the sprite's own onBeforeRender to compute a scale:
 *  a CSS pixel height and a projection matrix with a plausible focal term (index 5). */
function fakeFrame(cssHeight = 600, focal = 1.5) {
  const renderer = { domElement: { clientHeight: cssHeight } } as unknown as THREE.WebGLRenderer;
  const camera = { projectionMatrix: { elements: [0, 0, 0, 0, 0, focal, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0] } } as unknown as THREE.PerspectiveCamera;
  return { renderer, camera };
}

test("a freshly added screen billboard starts at scale zero, not the default (1,1,1)", () => {
  const scene = new THREE.Scene();
  const layer = createThreeBillboardLayer(scene, LAYER_NAME);
  try {
    layer.add(screenBillboard());
    const group = scene.getObjectByName(LAYER_NAME) as THREE.Group;
    const sprite = group.children[0] as THREE.Sprite;
    // The bug this guards: nothing set the scale until the sprite's own onBeforeRender first ran,
    // so three.js' per-frame matrixWorld pass -- which runs BEFORE any onBeforeRender -- baked in
    // the untouched default (1,1,1) for that first frame: a screen-sized billboard flashing huge.
    assert.deepEqual(sprite.scale.toArray(), [0, 0, 1]);
  } finally {
    layer.dispose();
  }
});

test("onBeforeRender's own matrixWorld is refreshed at once, not left stale from before the scale change", () => {
  const scene = new THREE.Scene();
  const layer = createThreeBillboardLayer(scene, LAYER_NAME);
  try {
    layer.add(screenBillboard({ height: 40 }));
    const group = scene.getObjectByName(LAYER_NAME) as THREE.Group;
    const sprite = group.children[0] as THREE.Sprite;

    // Simulate three.js' own per-frame order: matrixWorld is computed for the whole scene first
    // (from the scale as it stands -- still zero), and only then is onBeforeRender called.
    scene.updateMatrixWorld(true);
    assert.deepEqual(sprite.matrixWorld.elements[0], 0, "matrixWorld still reflects the zero scale before onBeforeRender runs");

    const { renderer, camera } = fakeFrame();
    (sprite.onBeforeRender as (r: THREE.WebGLRenderer, s: THREE.Scene, c: THREE.PerspectiveCamera) => void)(renderer, scene, camera);

    assert.notEqual(sprite.scale.x, 0, "onBeforeRender computed a real scale");
    // Without the fix, matrixWorld is only ever refreshed by the NEXT scene.updateMatrixWorld()
    // call -- a frame too late for what is about to be drawn this frame. With it, onBeforeRender
    // brings matrixWorld in step with the new scale itself, immediately.
    const expected = new THREE.Matrix4().compose(sprite.position, sprite.quaternion, sprite.scale);
    for (let i = 0; i < 16; i++) {
      assert.ok(Math.abs(sprite.matrixWorld.elements[i] - expected.elements[i]) < 1e-9, `element ${i}`);
    }
  } finally {
    layer.dispose();
  }
});

test("a world-sized billboard (no onBeforeRender scaling) is unaffected: its scale is set once, from height/aspect", () => {
  const scene = new THREE.Scene();
  const layer = createThreeBillboardLayer(scene, LAYER_NAME);
  try {
    layer.add(screenBillboard({ sizing: "world", height: 2 }));
    const group = scene.getObjectByName(LAYER_NAME) as THREE.Group;
    const sprite = group.children[0] as THREE.Sprite;
    assert.equal(sprite.scale.y, 2);
    assert.notEqual(sprite.scale.y, 0);
  } finally {
    layer.dispose();
  }
});
