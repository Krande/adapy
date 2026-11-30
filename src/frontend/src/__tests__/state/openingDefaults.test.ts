// A new door/window/hatch from the 3D menu keeps its fixed default size (1.3 x 2.6 for a door,
// 1.3 x 1.3 at a 1.3 m sill for a window, 1.95 x 1.95 for a hatch -- every default a multiple of
// the 0.65 m grid step) even on a coarse grid that would otherwise round it down (or to
// nothing): only the opening's POSITION snaps to the grid, never its size.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ProceduralDoc } from "@/services/viewerApi";

await import("../fixtures/panelRealm");

const { useCellBuilderStore } = await import("@/state/cellBuilderStore");

const doc = {
  schema_version: "1.1",
  grid: {},
  blueprint: {},
  spaces: [{ NAME: "deck", X: 0, Y: 0, Z: 0, DX: 5.2, DY: 7.8, DZ: 3.9 }],
  equipments: [],
  openings: [],
} as unknown as ProceduralDoc;

const st = () => useCellBuilderStore.getState();
const added = () => Object.values(st().cells).find((c) => c.kind === "opening")!;
const space = () => Object.values(st().cells).find((c) => c.kind === "cell")!;

function setup(gridStep: number) {
  st().open("m", "Model", 1, doc);
  st().setGridStep(gridStep);
}

test("a new door is 1.3 wide x 2.6 high, unrounded on a 1.0 m grid", () => {
  setup(1.0);
  // Face 3 = -Y: width runs along X, height along Z.
  st().insertOpeningOnFace(space().id, 3, "door");
  const o = added();
  assert.equal(o.size[0], 1.3, "width stays exact");
  assert.equal(o.size[2], 2.6, "height stays exact");
  // The position (centred at X=2.6, half-width 0.65 either side) still snaps to the grid.
  assert.equal(o.origin[0], Math.round(2.6 - 1.3 / 2), "position snaps to the grid");
});

test("a new window is 1.3 wide x 1.3 high, seated at a 1.3 m sill (unrounded on its own 0.65 m grid)", () => {
  setup(0.65); // 1.3's own grid: the sill lands exactly on it, unlike a 1.0 m grid
  // Face 3 = -Y: width runs along X, height along Z.
  st().insertOpeningOnFace(space().id, 3, "window");
  const o = added();
  assert.equal(o.size[0], 1.3, "width stays exact, whatever the grid step");
  assert.equal(o.size[2], 1.3, "height stays exact, whatever the grid step");
  // Unlike the opening's SIZE, its sill (the Z of its POSITION) does snap to the grid --
  // exactly 1.3 on its own 0.65 m grid, so this is unrounded, not merely coincidental.
  assert.equal(o.origin[2], 1.3, "seated at a 1.3 m sill above the floor (cell origin Z = 0)");
});

test("a new hatch is 1.95 x 1.95, unrounded on a 1.0 m grid", () => {
  setup(1.0);
  // Face 4 = +Z (roof): the hatch spans X and Y, thin through Z.
  st().insertOpeningOnFace(space().id, 4, "opening");
  const o = added();
  assert.equal(o.size[0], 1.95, "X extent stays exact");
  assert.equal(o.size[1], 1.95, "Y extent stays exact");
  // The position still snaps to the grid.
  assert.equal(o.origin[0], Math.round(5.2 / 2 - 1.95 / 2));
  assert.equal(o.origin[1], Math.round(7.8 / 2 - 1.95 / 2));
});

test("a door's size is unaffected by the grid step (no rounding at all)", () => {
  setup(0.65); // the grid that used to round a 0.9 m door down to 0.65 m
  st().insertOpeningOnFace(space().id, 3, "door");
  const o = added();
  assert.equal(o.size[0], 1.3);
  assert.equal(o.size[2], 2.6);
});
