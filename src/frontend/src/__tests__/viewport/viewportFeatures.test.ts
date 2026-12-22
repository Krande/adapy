// What each viewport says it cannot do (`ViewportApi.unavailable`).

import assert from "node:assert/strict";
import { test } from "node:test";

await import("../fixtures/panelRealm");

const { createNativeViewportApi } = await import("@/viewport/native/nativeViewportApi");
const { createThreeViewport } = await import("@/viewport/api/threeViewport");

test("scene annotations are unavailable on the three.js-free viewport, with a reason", () => {
  const api = createNativeViewportApi({} as never);
  assert.match(api.unavailable("scene-annotations") ?? "", /not drawn in this view yet/);
  assert.equal(api.unavailable("fit-selection"), null);
  assert.equal(api.unavailable("orthographic"), null);
});

test("the three.js viewport has every feature", () => {
  const api = createThreeViewport({} as never);
  for (const feature of ["fit-selection", "orthographic", "scene-annotations"] as const) {
    assert.equal(api.unavailable(feature), null);
  }
});
