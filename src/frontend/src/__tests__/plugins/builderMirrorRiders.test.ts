// Builder mirror riders: a plugin can contribute its own rider kind to the builder's Mirror
// panel, feature-detectable on an older core. The registry itself (plugins/builderMirrorRiders.ts);
// mirrorSlice.ts's own use of it (mirrorRiderKinds/applyMirror) is covered in
// __tests__/state/mirrorSlice.test.ts.

import assert from "node:assert/strict";
import { test, afterEach } from "node:test";

import {
  builderMirrorRiders,
  registerBuilderMirrorRiders,
  releaseBuilderMirrorRiders,
  resetBuilderMirrorRiders,
  type BuilderMirrorRiderContext,
} from "@/plugins/builderMirrorRiders";

afterEach(() => resetBuilderMirrorRiders());

const ctx: BuilderMirrorRiderContext = {
  spaceNameMap: new Map([["Room", "Room_01"]]),
  axis: 0,
  planePosition: 10,
  structure: "Hull",
  docExtras: {},
};

test("feature-detectable: the hooks exist and are callable on @/viewer-core", async () => {
  const VC = await import("@/viewer-core");
  assert.equal(typeof VC.registerBuilderMirrorRiders, "function");
  assert.equal(typeof VC.releaseBuilderMirrorRiders, "function");
});

test("a registered rider comes back from builderMirrorRiders()", () => {
  assert.deepEqual(builderMirrorRiders(), []);
  const off = registerBuilderMirrorRiders({
    id: "test-rider",
    label: "Test rows",
    count: () => 2,
    apply: (c) => ({ ...c.docExtras, rows: 2 }),
  });
  try {
    const got = builderMirrorRiders();
    assert.equal(got.length, 1);
    assert.equal(got[0].id, "test-rider");
    assert.equal(got[0].count(ctx), 2);
    assert.deepEqual(got[0].apply(ctx), { rows: 2 });
  } finally {
    off();
  }
});

test("registering the same id again replaces the earlier rider", () => {
  registerBuilderMirrorRiders({ id: "test-rider", label: "A", count: () => 1, apply: (c) => c.docExtras });
  registerBuilderMirrorRiders({ id: "test-rider", label: "B", count: () => 2, apply: (c) => c.docExtras });
  const got = builderMirrorRiders();
  assert.equal(got.length, 1);
  assert.equal(got[0].label, "B");
});

test("the unregister only removes its OWN registration, even after a replace", () => {
  const off1 = registerBuilderMirrorRiders({ id: "test-rider", label: "A", count: () => 1, apply: (c) => c.docExtras });
  registerBuilderMirrorRiders({ id: "test-rider", label: "B", count: () => 2, apply: (c) => c.docExtras });
  off1(); // stale: "test-rider" has already been replaced
  assert.equal(builderMirrorRiders().length, 1, "the replacement rider is still there");
});

test("releaseBuilderMirrorRiders drops a rider by id", () => {
  registerBuilderMirrorRiders({ id: "test-rider", label: "A", count: () => 1, apply: (c) => c.docExtras });
  releaseBuilderMirrorRiders("test-rider");
  assert.deepEqual(builderMirrorRiders(), []);
});

test("a rider with no id is rejected; registering it is a safe no-op", () => {
  const off = registerBuilderMirrorRiders({ id: "", label: "A", count: () => 1, apply: (c) => c.docExtras });
  assert.deepEqual(builderMirrorRiders(), []);
  off(); // never throws
});
