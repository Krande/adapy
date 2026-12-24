// Builder duplicate riders: a plugin can contribute its own rider kind to the builder's Duplicate
// panel, feature-detectable on an older core. The registry itself (plugins/builderDuplicateRiders.ts);
// duplicateSlice.ts's own use of it (startDuplicate/applyDuplicate) is covered in
// __tests__/state/duplicateRiders.test.ts.

import assert from "node:assert/strict";
import { test, afterEach } from "node:test";

import {
  builderDuplicateRiders,
  registerBuilderDuplicateRiders,
  releaseBuilderDuplicateRiders,
  resetBuilderDuplicateRiders,
  type BuilderDuplicateRiderContext,
} from "@/plugins/builderDuplicateRiders";

afterEach(() => resetBuilderDuplicateRiders());

const ctx: BuilderDuplicateRiderContext = {
  spaceNameMap: new Map([["Room", "Room_01"]]),
  structure: "Hull",
  docExtras: {},
};

test("feature-detectable: the hooks exist and are callable on @/viewer-core", async () => {
  const VC = await import("@/viewer-core");
  assert.equal(typeof VC.registerBuilderDuplicateRiders, "function");
  assert.equal(typeof VC.releaseBuilderDuplicateRiders, "function");
});

test("a registered rider comes back from builderDuplicateRiders()", () => {
  assert.deepEqual(builderDuplicateRiders(), []);
  const off = registerBuilderDuplicateRiders({
    id: "test-rider",
    label: "Test rows",
    count: () => 2,
    apply: (c) => ({ ...c.docExtras, rows: 2 }),
  });
  try {
    const got = builderDuplicateRiders();
    assert.equal(got.length, 1);
    assert.equal(got[0].id, "test-rider");
    assert.equal(got[0].count(ctx), 2);
    assert.deepEqual(got[0].apply(ctx), { rows: 2 });
  } finally {
    off();
  }
});

test("registering the same id again replaces the earlier rider", () => {
  registerBuilderDuplicateRiders({ id: "test-rider", label: "A", count: () => 1, apply: (c) => c.docExtras });
  registerBuilderDuplicateRiders({ id: "test-rider", label: "B", count: () => 2, apply: (c) => c.docExtras });
  const got = builderDuplicateRiders();
  assert.equal(got.length, 1);
  assert.equal(got[0].label, "B");
});

test("the unregister only removes its OWN registration, even after a replace", () => {
  const off1 = registerBuilderDuplicateRiders({ id: "test-rider", label: "A", count: () => 1, apply: (c) => c.docExtras });
  registerBuilderDuplicateRiders({ id: "test-rider", label: "B", count: () => 2, apply: (c) => c.docExtras });
  off1(); // stale: "test-rider" has already been replaced
  assert.equal(builderDuplicateRiders().length, 1, "the replacement rider is still there");
});

test("releaseBuilderDuplicateRiders drops a rider by id", () => {
  registerBuilderDuplicateRiders({ id: "test-rider", label: "A", count: () => 1, apply: (c) => c.docExtras });
  releaseBuilderDuplicateRiders("test-rider");
  assert.deepEqual(builderDuplicateRiders(), []);
});

test("a rider with no id is rejected; registering it is a safe no-op", () => {
  const off = registerBuilderDuplicateRiders({ id: "", label: "A", count: () => 1, apply: (c) => c.docExtras });
  assert.deepEqual(builderDuplicateRiders(), []);
  off(); // never throws
});

test("duplicate and mirror riders are registered apart: the same id in one says nothing of the other", async () => {
  const { builderMirrorRiders } = await import("@/plugins/builderMirrorRiders");
  registerBuilderDuplicateRiders({ id: "test-rider", label: "A", count: () => 1, apply: (c) => c.docExtras });
  assert.deepEqual(builderMirrorRiders(), []);
});
