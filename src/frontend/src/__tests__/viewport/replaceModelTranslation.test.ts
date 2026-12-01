// A compile/recompile (or FEA) result replaces the scene with `translate: true` so the model does not
// re-centre under a still camera. `clearScene` releases the scene frame with what it clears
// (state/sceneFrameStore), so `replaceModelNow` pins the frame across the teardown, for
// `setupModelLoaderAsync`'s placement to join it.
//
// This only exercises the frame around `clearScene`: with no mounted viewer, `replaceModelNow` logs
// "No scene found" and returns right after it, before the GLTF load. A replace that then places
// nothing leaves nothing that holds the frame, so the frame goes once the pin is let go -- that is
// the lifecycle, not a loss.

import assert from "node:assert/strict";
import { test } from "node:test";

// Answers vite's `?worker` imports (the FEA streaming teardown, pulled in by clearScene).
await import("../fixtures/panelRealm");

const { replace_model } = await import("@/utils/scene/handlers/update_scene_from_message");
const { pinSceneFrame, resetSceneFrame, sceneFramePinReasons, sceneOffset, setSceneOffset, useSceneFrameStore } = await import(
  "@/state/sceneFrameStore"
);

test("a replace with translate:true holds the scene's frame across its teardown", async () => {
  resetSceneFrame();
  setSceneOffset([1, 2, 3]);
  const pinned: boolean[] = [];
  const offsets: unknown[] = [];
  const unsubscribe = useSceneFrameStore.subscribe((s) => {
    pinned.push(sceneFramePinReasons().includes("a replace keeps its place"));
    offsets.push(s.offset);
  });
  try {
    await replace_model({ url: "blob:test", sourceName: "a.glb", translate: true });
  } finally {
    unsubscribe();
  }
  assert.ok(pinned.some(Boolean), "pinned while it ran");
  assert.ok(!offsets.slice(0, -1).includes(null), "the offset survived the teardown while pinned");
  assert.deepEqual(sceneFramePinReasons(), [], "and the pin is let go");
});

test("a replace without translate re-centres: the teardown releases the frame", async () => {
  resetSceneFrame();
  setSceneOffset([4, 5, 6]);
  await replace_model({ url: "blob:test", sourceName: "a.glb" });
  assert.equal(sceneOffset(), null);
});

test("a replace inside a pinned mode keeps the mode's frame", async () => {
  resetSceneFrame();
  const release = pinSceneFrame("cell builder", { offset: [7, 8, 9] });
  try {
    await replace_model({ url: "blob:test", sourceName: "a.glb" });
    assert.deepEqual(sceneOffset(), [7, 8, 9]);
  } finally {
    release();
  }
  assert.equal(sceneOffset(), null, "released with nothing loaded, the frame goes");
});

test("a replace with translate:true but no frame yet does not invent one", async () => {
  resetSceneFrame();
  await replace_model({ url: "blob:test", sourceName: "a.glb", translate: true });
  assert.equal(sceneOffset(), null);
});
