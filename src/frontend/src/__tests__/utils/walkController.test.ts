import assert from "node:assert/strict";
import { test } from "node:test";

import {
  applyLookDelta,
  defaultWalkSpeedForBounds,
  MAX_PITCH,
  poseToWalkOrientation,
  stepWalkPose,
  walkBasis,
} from "@/utils/camera/walkController";
import { downloadBasename } from "@/services/compute/proceduralIo";

test("poseToWalkOrientation + walkBasis round-trip in both Y-up and Z-up frames", () => {
  const yUp = poseToWalkOrientation([0, 2, 10], [0, 2, 0], [0, 1, 0]);
  const bY = walkBasis(yUp);
  assert.ok(Math.abs(bY.forward[2] + 1) < 1e-6);
  assert.ok(Math.abs(bY.right[0] - 1) < 1e-6);

  const zUp = poseToWalkOrientation([0, 0, 2], [0, 10, 2], [0, 0, 1]);
  const bZ = walkBasis(zUp);
  assert.ok(Math.abs(bZ.forward[1] - 1) < 1e-6);
  assert.ok(Math.abs(bZ.right[0] - 1) < 1e-6);
});

test("stepWalkPose advances forward, strafes right, moves vertically, and clamps pitch", () => {
  const o = poseToWalkOrientation([0, 0, 2], [0, 5, 2], [0, 0, 1]);
  const fwd = stepWalkPose([0, 0, 2], o, { forward: true }, 0.1, 10);
  assert.equal(fwd.moved, true);
  assert.ok(Math.abs(fwd.eye[1] - 1.0) < 1e-6);
  assert.ok(Math.abs(fwd.eye[2] - 2.0) < 1e-6);

  const up = stepWalkPose([0, 0, 2], o, { up: true, sprint: true }, 0.1, 10);
  assert.ok(Math.abs(up.eye[2] - 5.0) < 1e-6);

  const clamped = applyLookDelta(o, 0, -10000);
  assert.equal(clamped.pitch, MAX_PITCH);
});

test("defaultWalkSpeedForBounds scales sensibly with model diagonal", () => {
  assert.equal(defaultWalkSpeedForBounds(null), 3.0);
  assert.equal(defaultWalkSpeedForBounds([0, 0, 0, 1, 1, 1]), 1.5);
  assert.equal(defaultWalkSpeedForBounds([0, 0, 0, 500, 500, 500]), 12.0);
});

test("downloadBasename strips folder prefixes so browser downloads never double the name", () => {
  assert.equal(
    downloadBasename("box_with_openings_in_girderlines/box_with_openings_in_girderlines"),
    "box_with_openings_in_girderlines",
  );
  assert.equal(downloadBasename("a\\b\\model.xlsx"), "model.xlsx");
  assert.equal(downloadBasename("   "), "procedural-model");
});
