// A source's glTF `asset.extras`: core carries whatever a procedural engine embedded in
// the compiled GLB that it does not itself interpret (e.g. an engine's generated grid), keyed
// by source name, for a plugin to read back through `getAssetExtras` (re-exported on
// `@/viewer-core/scene`).

import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

// Enough of a browser for the store modules to load under `node --test`.
await import("../fixtures/panelRealm");

const { useModelState, getAssetExtras } = await import("@/state/modelState");

afterEach(() => {
  useModelState.getState().clearLoadedSources();
});

test("getAssetExtras is undefined for a source nothing was set on", () => {
  assert.equal(getAssetExtras("nothing.glb"), undefined);
});

test("setAssetExtras records extras per source name, read back verbatim", () => {
  const extras = { generated_grid: { S1: { faces: { x: [0, 10], y: [], z: [] } } } };
  useModelState.getState().setAssetExtras("procedural:S1", extras);
  assert.deepEqual(getAssetExtras("procedural:S1"), extras);
  // A different source is unaffected.
  assert.equal(getAssetExtras("other.glb"), undefined);
});

test("setAssetExtras with null/undefined/empty clears what was there", () => {
  useModelState.getState().setAssetExtras("a.glb", { model_stats: {} });
  assert.notEqual(getAssetExtras("a.glb"), undefined);

  useModelState.getState().setAssetExtras("a.glb", null);
  assert.equal(getAssetExtras("a.glb"), undefined);

  useModelState.getState().setAssetExtras("a.glb", { model_stats: {} });
  useModelState.getState().setAssetExtras("a.glb", {});
  assert.equal(getAssetExtras("a.glb"), undefined, "an empty object clears it the same as null");
});

test("unregisterLoadedSource drops that source's extras, keeps the rest", () => {
  useModelState.getState().registerLoadedSourceName("procedural:A");
  useModelState.getState().registerLoadedSourceName("procedural:B");
  useModelState.getState().setAssetExtras("procedural:A", { generated_grid: {} });
  useModelState.getState().setAssetExtras("procedural:B", { generated_grid: {} });

  useModelState.getState().unregisterLoadedSource("procedural:A");
  assert.equal(getAssetExtras("procedural:A"), undefined);
  assert.notEqual(getAssetExtras("procedural:B"), undefined, "unloading one source must not drop another's extras");
});

test("clearLoadedSources drops every source's extras", () => {
  useModelState.getState().registerLoadedSourceName("procedural:A");
  useModelState.getState().setAssetExtras("procedural:A", { generated_grid: {} });
  useModelState.getState().clearLoadedSources();
  assert.equal(getAssetExtras("procedural:A"), undefined);
});
