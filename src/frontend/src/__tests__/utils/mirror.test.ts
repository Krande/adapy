// Mirror geometry (utils/cellbuilder/mirror.ts): where the plane sits for each mode, reflecting
// a box, a face side / SPACE_SIDE, and an equipment rotation. Pure, no store, no scene.

import assert from "node:assert/strict";
import { test } from "node:test";

import { mirrorBox, mirrorPlanePosition, mirrorRotation, mirrorSide, mirrorSpaceSide, unionBounds } from "@/utils/cellbuilder/mirror";
import { BOX_FACE_SIDES, type Vec3 } from "@/utils/cellbuilder/snap";

test("unionBounds: the union box of several, null for none", () => {
  assert.equal(unionBounds([]), null);
  const a = { origin: [0, 0, 0] as Vec3, size: [2, 2, 2] as Vec3 };
  const b = { origin: [5, -1, 0] as Vec3, size: [1, 1, 1] as Vec3 };
  assert.deepEqual(unionBounds([a, b]), { min: [0, -1, 0], max: [6, 2, 2] });
});

test("mirrorPlanePosition: centre/min/max/grid/custom, each plus an offset", () => {
  const bounds = { min: [0, 0, 0] as Vec3, max: [4, 4, 4] as Vec3 };
  assert.equal(mirrorPlanePosition(bounds, 0, "centre", 0, 0.1), 2);
  assert.equal(mirrorPlanePosition(bounds, 0, "min", 0, 0.1), 0);
  assert.equal(mirrorPlanePosition(bounds, 0, "max", 0, 0.1), 4);
  assert.equal(mirrorPlanePosition(bounds, 0, "grid", 0, 1.3), 2.6, "the centre (2) rounds to the nearest 1.3 m line");
  assert.equal(mirrorPlanePosition(bounds, 0, "custom", 7.5, 0.1), 7.5, "an absolute coordinate, bounds ignored");
  assert.equal(mirrorPlanePosition(bounds, 0, "centre", 1.5, 0.1), 3.5, "offset shifts the plane off its mode's own position");
  assert.equal(mirrorPlanePosition(null, 0, "centre", 3, 0.1), 3, "no bounds: every mode but custom falls back to the offset alone");
});

test("mirrorBox: the far face becomes the near one; size and the other axes are unchanged", () => {
  const box = { origin: [1, 5, 0] as Vec3, size: [2, 3, 4] as Vec3 };
  // Mirror about X = 10: far face at x = 1+2 = 3 -> 2*10-3 = 17.
  const m = mirrorBox(box, 0, 10);
  assert.deepEqual(m, { origin: [17, 5, 0], size: [2, 3, 4] });
  // Mirroring twice about the same plane is the identity (a reflection is its own inverse).
  assert.deepEqual(mirrorBox(m, 0, 10), box);
});

test("mirrorBox about the box's own centre flips it onto itself", () => {
  const box = { origin: [0, 0, 0] as Vec3, size: [4, 2, 2] as Vec3 };
  const centre = 2; // (0+0+4)/2
  assert.deepEqual(mirrorBox(box, 0, centre), box);
});

test("mirrorSide: flips to the opposite face on the SAME axis only", () => {
  const plusX = BOX_FACE_SIDES.find((s) => s.label === "+X")!;
  const plusY = BOX_FACE_SIDES.find((s) => s.label === "+Y")!;
  assert.equal(mirrorSide(plusX, 0).label, "-X");
  assert.equal(mirrorSide(plusX, 1).label, "+X", "a different axis: untouched");
  assert.equal(mirrorSide(plusY, 1).label, "-Y");
});

test("mirrorSpaceSide: the stored SPACE_SIDE ('X'/'-X'/...) flips the same way", () => {
  assert.equal(mirrorSpaceSide("X", 0), "-X");
  assert.equal(mirrorSpaceSide("-X", 0), "X");
  assert.equal(mirrorSpaceSide("Y", 0), "Y", "a different axis: untouched");
  assert.equal(mirrorSpaceSide("Z", 2), "-Z");
  assert.equal(mirrorSpaceSide("bogus", 0), undefined);
});

test("mirrorRotation: the mirrored axis's own rotation stays, the other two negate", () => {
  const r = [10, 20, 30] as const;
  assert.deepEqual(mirrorRotation([...r], 0), [10, -20, -30]);
  assert.deepEqual(mirrorRotation([...r], 1), [-10, 20, -30]);
  assert.deepEqual(mirrorRotation([...r], 2), [-10, -20, 30]);
});
