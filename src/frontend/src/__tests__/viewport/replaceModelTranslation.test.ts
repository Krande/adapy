// A compile/recompile result replaces the scene with `translate: true` so the model does not
// re-centre under a still camera. `clearScene` always wipes the cached translation
// (clear_scene.ts), so `replaceModelNow` must capture it before the teardown and put it back
// after, for `setupModelLoaderAsync`'s `reuseCurrent: translate` to have anything to reuse.
//
// This only exercises the capture/restore around `clearScene`: with no mounted viewer,
// `replaceModelNow` logs "No scene found" and returns right after that, before the GLTF load.

import assert from "node:assert/strict";
import { test } from "node:test";
import * as THREE from "three";

// Answers vite's `?worker` imports (the FEA streaming teardown, pulled in by clearScene).
await import("../fixtures/panelRealm");

const { replace_model } = await import("@/utils/scene/handlers/update_scene_from_message");
const { load_glb_from_bytes } = await import("@/utils/scene/handlers/view_file_object_from_server");
const { useModelState } = await import("@/state/modelState");

test("a replace with translate:true keeps the scene's translation across the teardown", async () => {
  useModelState.getState().setTranslation(new THREE.Vector3(1, 2, 3));
  await replace_model({ url: "blob:test", sourceName: "a.glb", translate: true });
  const kept = useModelState.getState().translation;
  assert.ok(kept, "the translation survives clearScene");
  assert.deepEqual(kept!.toArray(), [1, 2, 3]);
});

test("a replace without translate re-centres: clearScene's wipe is left in place", async () => {
  useModelState.getState().setTranslation(new THREE.Vector3(4, 5, 6));
  await replace_model({ url: "blob:test", sourceName: "a.glb" });
  assert.equal(useModelState.getState().translation, null);
});

test("a replace with translate:true but nothing cached yet does not invent one", async () => {
  useModelState.setState({ translation: null });
  await replace_model({ url: "blob:test", sourceName: "a.glb", translate: true });
  assert.equal(useModelState.getState().translation, null);
});

// A browser-compiled procedural preview's own in-memory-bytes load (jobsSlice.ts's
// `runBrowserCompile`, the ONLY caller of `load_glb_from_bytes`) always wants exactly the same
// `translate: true` `load_glb_by_url_rest`'s own caller (`viewResult`, the server compile path)
// already passes explicitly -- so the compiled preview reuses the open topology's translation
// instead of recentring on its own box. Missing this, a session's FIRST preview of a multi-cell
// topology (nothing else loaded yet, so `loadModel` falls back to its own "replace" default of
// translate: false) recentred on its OWN geometry and drifted away from the topology cells by
// however far the two boxes differ -- which is nearly always nonzero, since a compiled result is
// rarely an exact copy of the nominal cell boxes.
test("load_glb_from_bytes (the in-browser compile preview's own loader) always keeps the scene's translation, even on a session's first load", async () => {
  useModelState.getState().setTranslation(new THREE.Vector3(-13, -6.5, 0.65));
  await load_glb_from_bytes(new Uint8Array([1, 2, 3]), "procedural:frame", false, "replaceSource");
  const kept = useModelState.getState().translation;
  assert.ok(kept, "the topology's own translation survives the preview's load, not recomputed from its own box");
  assert.deepEqual(kept!.toArray(), [-13, -6.5, 0.65]);
});
