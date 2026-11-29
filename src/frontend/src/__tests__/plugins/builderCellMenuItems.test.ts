// Builder cell-menu items: a plugin can contribute rows to the builder's 3D right-click
// menu for a picked space SIDE, feature-detectable on an older core. The registry itself
// (plugins/builderCellMenuItems.ts); CellBuilderContextMenu.tsx's rendering is a thin,
// type-checked pass-through over `builderCellMenuItemsFor`, not retested here (it needs a real
// DOM portal this suite has none of).

import assert from "node:assert/strict";
import { test, afterEach } from "node:test";

import {
  builderCellMenuItemsFor,
  registerBuilderCellMenuItems,
  releaseBuilderCellMenuItems,
  resetBuilderCellMenuItems,
  type BuilderCellMenuContext,
} from "@/plugins/builderCellMenuItems";

afterEach(() => resetBuilderCellMenuItems());

const ctx: BuilderCellMenuContext = {
  cellId: "room",
  faceIndex: 1,
  side: { axis: 0, positive: false, label: "-X" },
};

test("feature-detectable: the hook exists and is callable on @/viewer-core", async () => {
  const VC = await import("@/viewer-core");
  assert.equal(typeof VC.registerBuilderCellMenuItems, "function");
  assert.equal(typeof VC.releaseBuilderCellMenuItems, "function");
});

test("a registered provider's items come back for the picked side, named by owner", () => {
  assert.deepEqual(builderCellMenuItemsFor(ctx), []);
  const off = registerBuilderCellMenuItems({
    owner: "test-plugin",
    items: (c) => [{ key: "add-mod", label: `Add modification (${c.side.label})`, onClick: () => {} }],
  });
  try {
    const got = builderCellMenuItemsFor(ctx);
    assert.equal(got.length, 1);
    assert.equal(got[0].owner, "test-plugin");
    assert.equal(got[0].item.label, "Add modification (-X)");
  } finally {
    off();
  }
});

test("the provider receives the exact cell id, face index and side it was opened on", () => {
  let got: BuilderCellMenuContext | null = null;
  const off = registerBuilderCellMenuItems({
    owner: "test-plugin",
    items: (c) => {
      got = c;
      return [];
    },
  });
  try {
    builderCellMenuItemsFor(ctx);
    assert.deepEqual(got, ctx);
  } finally {
    off();
  }
});

test("registering the same owner again replaces its provider", () => {
  registerBuilderCellMenuItems({ owner: "test-plugin", items: () => [{ key: "a", label: "A", onClick: () => {} }] });
  registerBuilderCellMenuItems({ owner: "test-plugin", items: () => [{ key: "b", label: "B", onClick: () => {} }] });
  const got = builderCellMenuItemsFor(ctx);
  assert.equal(got.length, 1);
  assert.equal(got[0].item.label, "B");
});

test("the unregister only removes its OWN registration, even after a replace", () => {
  const off1 = registerBuilderCellMenuItems({ owner: "test-plugin", items: () => [{ key: "a", label: "A", onClick: () => {} }] });
  registerBuilderCellMenuItems({ owner: "test-plugin", items: () => [{ key: "b", label: "B", onClick: () => {} }] });
  off1(); // stale: "test-plugin" has already been replaced
  assert.equal(builderCellMenuItemsFor(ctx).length, 1, "the replacement provider is still there");
});

test("releaseBuilderCellMenuItems (scene.remove(owner)) drops an owner's provider", () => {
  registerBuilderCellMenuItems({ owner: "test-plugin", items: () => [{ key: "a", label: "A", onClick: () => {} }] });
  releaseBuilderCellMenuItems("test-plugin");
  assert.deepEqual(builderCellMenuItemsFor(ctx), []);
});

test("a provider with no owner is rejected; registering it is a safe no-op", () => {
  const off = registerBuilderCellMenuItems({ owner: "", items: () => [{ key: "a", label: "A", onClick: () => {} }] });
  assert.deepEqual(builderCellMenuItemsFor(ctx), []);
  off(); // never throws
});

test("one provider's items() throwing does not take down another's", () => {
  registerBuilderCellMenuItems({
    owner: "bad",
    items: () => {
      throw new Error("boom");
    },
  });
  registerBuilderCellMenuItems({ owner: "good", items: () => [{ key: "a", label: "A", onClick: () => {} }] });
  const got = builderCellMenuItemsFor(ctx);
  assert.equal(got.length, 1);
  assert.equal(got[0].owner, "good");
});

test("items() is asked fresh for every pick -- a floor/roof pick is told its own side", () => {
  const sides: string[] = [];
  registerBuilderCellMenuItems({
    owner: "test-plugin",
    items: (c) => {
      sides.push(c.side.label);
      return [];
    },
  });
  builderCellMenuItemsFor({ cellId: "room", faceIndex: 4, side: { axis: 2, positive: true, label: "+Z" } });
  builderCellMenuItemsFor({ cellId: "room", faceIndex: 1, side: { axis: 0, positive: false, label: "-X" } });
  assert.deepEqual(sides, ["+Z", "-X"]);
});
