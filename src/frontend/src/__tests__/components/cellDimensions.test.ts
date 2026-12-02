// The resized cell's dimension lines (the length labels, and which edges they go on) and the
// moved cell's offsets (signed labels, one leg per changed axis).

import assert from "node:assert/strict";
import { test } from "node:test";

import { BOX_FACE_SIDES, faceCenter } from "@/utils/cellbuilder/snap";

const mod = await import("@/components/viewer/cellbuilder/cellDimensions");
const { dimensionLines, formatLength, labelPlacement } = mod;

test("lengths in metres, at most three decimals, no trailing zeros", () => {
  assert.equal(formatLength(6.875), "6.875m");
  assert.equal(formatLength(3.2), "3.2m");
  assert.equal(formatLength(4.35), "4.35m");
  assert.equal(formatLength(4), "4m");
  assert.equal(formatLength(1.23456), "1.235m");
  assert.equal(formatLength(0.1 + 0.2), "0.3m", "float dust is not shown");
  assert.equal(formatLength(-0.0001), "0m");
});

test("one line per axis, on the edge facing the eye, just outside the box", () => {
  const cell = { origin: [0, 0, 0] as [number, number, number], size: [6, 4, 3] as [number, number, number] };
  // Eye at +X, -Y, +Z of the box.
  const lines = dimensionLines(cell, [20, -10, 15], 0.2);
  assert.deepEqual(lines.map((l) => l.axis), [0, 1, 2]);
  const [x, y, z] = lines;
  assert.deepEqual([x.from, x.to, x.length], [[0, -0.2, 3.2], [6, -0.2, 3.2], 6], "X: the near (-Y) top (+Z) edge");
  assert.deepEqual([y.from, y.to, y.length], [[6.2, 0, 3.2], [6.2, 4, 3.2], 4], "Y: the +X top edge");
  assert.deepEqual([z.from, z.to, z.length], [[6.2, -0.2, 0], [6.2, -0.2, 3], 3], "Z: the +X -Y corner");
  // The camera goes round to -X: the Y and Z lines move to that side.
  const moved = dimensionLines(cell, [-20, -10, 15], 0.2);
  assert.equal(moved[1].from[0], -0.2);
  assert.equal(moved[2].from[0], -0.2);
  assert.notDeepEqual(moved.map((l) => l.sides), lines.map((l) => l.sides));
});

test("a label sits a quarter along its line, pushed an extra gap past it", () => {
  const from: [number, number, number] = [0, 4.2, 3.2];
  const to: [number, number, number] = [6, 4.2, 3.2];
  const sides: [number, number] = [1, 1]; // the line's own offset direction, per axis OTHER_AXES[0]=[1,2]
  const gap = 0.2;
  const label = labelPlacement(from, to, 0, sides, gap);
  // A quarter along the line (X), not its midpoint at 3 -- the resize handle's own edge
  // midpoint, which the label must not share in a near-axis view.
  assert.equal(label[0], 1.5);
  // Pushed an extra `gap` beyond the line's own clearance in the two other axes.
  assert.equal(label[1], 4.2 + gap);
  assert.equal(label[2], 3.2 + gap);
});

test("a resize label never lands on a face handle in a near-axis (top) view", () => {
  const cell = { origin: [0, 0, 0] as [number, number, number], size: [6, 4, 3] as [number, number, number] };
  const gap = 0.2;
  // Looking almost straight down: X and Y are the screen axes, Z is depth.
  const lines = dimensionLines(cell, [10, 10, 50], gap);
  for (const line of lines) {
    const label = labelPlacement(line.from, line.to, line.axis, line.sides, gap);
    for (let fi = 0; fi < BOX_FACE_SIDES.length; fi++) {
      const side = BOX_FACE_SIDES[fi];
      if (side.axis === 2) continue; // the view (depth) axis: never a screen collision
      const handle = faceCenter(cell, fi);
      const onScreen = Math.hypot(handle[0] - label[0], handle[1] - label[1]);
      assert.ok(onScreen > gap, `axis ${line.axis}'s label sits ${onScreen}m from the ${side.label} handle`);
    }
  }
});

test("a move's offsets are signed, at most three decimals", () => {
  const { formatOffset } = mod;
  assert.equal(formatOffset(3.25), "+3.25m");
  assert.equal(formatOffset(-1.5), "-1.5m");
  assert.equal(formatOffset(0.1 + 0.2), "+0.3m");
  assert.equal(formatOffset(2.12345), "+2.123m");
  assert.equal(formatOffset(-0.0001), "0m", "no sign on nothing");
});

test("a move measures one leg per changed axis, chained from the start centre to the current one", () => {
  const { moveLines } = mod;
  const start = { origin: [0, 0, 0] as [number, number, number], size: [2, 4, 2] as [number, number, number] };
  assert.deepEqual(moveLines(start, start), [], "not moved: no lines");
  // Along X only.
  const x = moveLines(start, { origin: [3.25, 0, 0], size: start.size });
  assert.deepEqual(x, [{ axis: 0, from: [1, 2, 1], to: [4.25, 2, 1], offset: 3.25 }]);
  // X and Z (back and up): two legs, the second starting where the first ends.
  const xz = moveLines(start, { origin: [-1.5, 0, 3], size: start.size });
  assert.deepEqual(xz.map((l) => l.axis), [0, 2]);
  assert.deepEqual(xz[0].to, xz[1].from);
  assert.deepEqual(xz[1].to, [-0.5, 2, 4], "ends at the current centre");
  assert.deepEqual(xz.map((l) => l.offset), [-1.5, 3]);
  // All three, and float dust below a millimetre is not a leg.
  const xyz = moveLines(start, { origin: [1, -2, 0.5], size: start.size });
  assert.deepEqual(xyz.map((l) => l.axis), [0, 1, 2]);
  assert.deepEqual(moveLines(start, { origin: [0.0004, 0, 0], size: start.size }), []);
});
