import assert from "node:assert/strict";
import { test } from "node:test";

import {
  applyLookDelta,
  defaultWalkSpeedForBounds,
  LOOK_DISTANCE,
  MAX_PITCH,
  pegmanDropOverlayGeometry,
  pegmanDropPose,
  poseToWalkOrientation,
  stepWalkPose,
  WALK_EYE_HEIGHT,
  walkBasis,
} from "@/utils/camera/walkController";
import { useWalkModeStore } from "@/state/walkModeStore";
import { useProjectionStore } from "@/state/projectionStore";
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

test("pegmanDropPose places eye at eye height above hit with a level horizon in Z-up and Y-up", () => {
  // Z-up: camera looking diagonally down from (-10, 0, 15) toward deck hit (5, 0, 10)
  const zDrop = pegmanDropPose([5, 0, 10], [-10, 0, 15], [5, 0, 10], [0, 0, 1]);
  assert.ok(Math.abs(zDrop.eye[0] - 5) < 1e-6);
  assert.ok(Math.abs(zDrop.eye[1] - 0) < 1e-6);
  assert.ok(Math.abs(zDrop.eye[2] - (10 + WALK_EYE_HEIGHT)) < 1e-6);
  // Looking horizontally along +X (level horizon: target.z === eye.z)
  assert.ok(Math.abs(zDrop.target[0] - (5 + LOOK_DISTANCE)) < 1e-6);
  assert.ok(Math.abs(zDrop.target[2] - zDrop.eye[2]) < 1e-6);

  // Y-up: camera looking straight down onto (2, 3, 4) -> falls back to looking toward model center (10, 3, 4)
  const yDrop = pegmanDropPose([2, 3, 4], [2, 30, 4], [2, 3, 4], [0, 1, 0], [0, 0, 0, 20, 6, 8]);
  assert.ok(Math.abs(yDrop.eye[1] - (3 + WALK_EYE_HEIGHT)) < 1e-6);
  assert.ok(Math.abs(yDrop.target[1] - yDrop.eye[1]) < 1e-6);
  assert.ok(yDrop.target[0] > yDrop.eye[0]);
});

test("pegmanDropOverlayGeometry builds horizontal ring and vertical eye-height stem", () => {
  const { ringSegments, stemSegments, eyePoint } = pegmanDropOverlayGeometry([1, 2, 5], [0, 0, 1], 0.5, 1.7, 16);
  assert.equal(ringSegments.length, (16 * 2 + 2) * 6);
  // Every ring vertex sits at z = 5.02 (2 cm lift above the surface)
  for (let i = 2; i < ringSegments.length; i += 3) {
    assert.ok(Math.abs(ringSegments[i] - 5.02) < 1e-6);
  }
  assert.equal(stemSegments.length, 6);
  assert.ok(Math.abs(stemSegments[2] - 5.02) < 1e-6);
  assert.ok(Math.abs(stemSegments[5] - 6.7) < 1e-6);
  assert.ok(Math.abs(eyePoint[0] - 1) < 1e-6 && Math.abs(eyePoint[1] - 2) < 1e-6 && Math.abs(eyePoint[2] - 6.7) < 1e-6);
});

test("useWalkModeStore.enterAt switches from ortho, stores pendingPose, and bumps poseVersion on re-drop", () => {
  useWalkModeStore.getState().exit();
  useProjectionStore.getState().setOrthographic(true);

  useWalkModeStore.getState().enterAt([1, 2, 3], [2, 2, 3], { animateMs: 250 });
  const s1 = useWalkModeStore.getState();
  assert.equal(s1.active, true);
  assert.equal(useProjectionStore.getState().orthographic, false);
  assert.equal(s1.restoreOrthoOnExit, true);
  assert.deepEqual(s1.pendingPose, { eye: [1, 2, 3], target: [2, 2, 3], animateMs: 250 });
  const v1 = s1.poseVersion;
  assert.deepEqual(useWalkModeStore.getState().consumePendingPose(), { eye: [1, 2, 3], target: [2, 2, 3], animateMs: 250 });
  assert.equal(useWalkModeStore.getState().pendingPose, null);

  // Re-dropping while already walking bumps poseVersion and keeps restoreOrthoOnExit
  useWalkModeStore.getState().enterAt([10, 20, 30], [11, 20, 30]);
  const s2 = useWalkModeStore.getState();
  assert.equal(s2.active, true);
  assert.equal(s2.poseVersion, v1 + 1);
  assert.equal(s2.restoreOrthoOnExit, true);

  useWalkModeStore.getState().exit();
  assert.equal(useProjectionStore.getState().orthographic, true);
});
