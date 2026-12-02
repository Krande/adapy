// Side by side on the three.js viewport: the loaded source's WRAPPER group (what
// setupModelLoader.ts registers, not the glTF scene itself) is the one applySideBySideOffset
// moves. The scene's recentring translation is baked into the glTF scene (the wrapper's own
// CHILD), once, at load time -- not into the wrapper. A live bug set the wrapper's "off" x to
// the translation itself, on top of the SAME translation the child already carried: the
// compiled result ended up shifted by its own recentring a second time, while anything whose
// wrapper this code never touched stayed correctly aligned. See side_by_side.ts.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

await import("../fixtures/panelRealm");

const { applySideBySideOffset } = await import("@/utils/scene/handlers/side_by_side");
const { sideBySideOffsetX } = await import("@/utils/cellbuilder/sideBySide");
const { loadedSourceGroups } = await import("@/state/modelState");
const { useModelState } = await import("@/state/modelState");

// The live numbers: a recentred scene (translation.x = -12.975) and a compiled result whose own
// file coordinates span model space [0, 26] (the 3-room doc's own box) -- the child's position
// carries the translation, exactly as setupModelLoader.ts's `gltf_scene.position.add(translation)`
// does; the wrapper (what loadedSourceGroups holds) starts untouched, at [0, 0, 0].
const TX = -12.975;
const FILE_MIN = 0;
const FILE_MAX = 26;

function fakeLoadedSource(name: string): { wrapper: THREE.Group; child: THREE.Mesh } {
  const wrapper = new THREE.Group();
  const geom = new THREE.BoxGeometry(FILE_MAX - FILE_MIN, 1, 1);
  geom.translate((FILE_MIN + FILE_MAX) / 2, 0, 0); // local/file-space box [FILE_MIN, FILE_MAX]
  const child = new THREE.Mesh(geom, new THREE.MeshBasicMaterial());
  child.position.x = TX; // the recentring translation, baked in once at load time
  wrapper.add(child);
  loadedSourceGroups.set(name, wrapper as never);
  return { wrapper, child };
}

function reset(): void {
  loadedSourceGroups.clear();
  useModelState.setState({ translation: null });
}

test("off (or overlay): the wrapper's neutral x is 0, not the scene's translation -- no double shift", () => {
  reset();
  useModelState.getState().setTranslation(new THREE.Vector3(TX, -6.5, 0.65));
  const { wrapper } = fakeLoadedSource("procedural:mini");
  try {
    applySideBySideOffset("procedural:mini", false, 26);
    assert.equal(wrapper.position.x, 0, "not translation.x -- the child already carries it");
  } finally {
    reset();
  }
});

test("on: still lands beside the topology's own (translated) right edge, whatever the recentring", () => {
  reset();
  useModelState.getState().setTranslation(new THREE.Vector3(TX, -6.5, 0.65));
  const { wrapper, child } = fakeLoadedSource("procedural:mini");
  try {
    const topologyMaxX = 26; // model space, same convention modelMaxX/builderMaxX use
    applySideBySideOffset("procedural:mini", true, topologyMaxX);
    const gap = Math.max((FILE_MAX - FILE_MIN) * 0.15, 1);
    assert.equal(wrapper.position.x, sideBySideOffsetX(topologyMaxX, FILE_MIN, FILE_MAX - FILE_MIN));
    // The combined (wrapper + child) world position of the result's own left edge sits exactly
    // `gap` past the topology's own WORLD right edge (topologyMaxX + the scene's translation):
    // the translation must cancel out of the offset itself, whatever it is.
    const resultWorldMinX = wrapper.position.x + child.position.x + FILE_MIN;
    assert.ok(
      Math.abs(resultWorldMinX - (topologyMaxX + TX + gap)) < 1e-9,
      `${resultWorldMinX} !== ${topologyMaxX + TX + gap}`,
    );
  } finally {
    reset();
  }
});

test("toggling on then off again lands exactly back at the neutral 0, not a drifted value", () => {
  reset();
  useModelState.getState().setTranslation(new THREE.Vector3(TX, 0, 0));
  const { wrapper } = fakeLoadedSource("procedural:mini");
  try {
    applySideBySideOffset("procedural:mini", true, 26);
    assert.notEqual(wrapper.position.x, 0);
    applySideBySideOffset("procedural:mini", false, 26);
    assert.equal(wrapper.position.x, 0);
  } finally {
    reset();
  }
});

test("no translation at all (a fresh, un-recentred scene): off is still 0, on is unaffected", () => {
  reset();
  const { wrapper } = fakeLoadedSource("procedural:mini");
  // No translation set at all in this test: undo the TX this helper bakes into the child by
  // default, so it stays at its own plain file position.
  wrapper.children[0].position.x = 0;
  try {
    applySideBySideOffset("procedural:mini", true, 26);
    assert.equal(wrapper.position.x, sideBySideOffsetX(26, FILE_MIN, FILE_MAX - FILE_MIN));
    applySideBySideOffset("procedural:mini", false, 26);
    assert.equal(wrapper.position.x, 0);
  } finally {
    reset();
  }
});
