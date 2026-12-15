import assert from "node:assert/strict";
import { test } from "node:test";

import {
  applyLookDelta,
  createCharacterState,
  defaultWalkSpeedForBounds,
  isFellBelowBounds,
  LOOK_DISTANCE,
  MAX_PITCH,
  measureHeadroom,
  pegmanDropOverlayGeometry,
  pegmanDropPose,
  pickWalkSpawnPose,
  poseToWalkOrientation,
  stepCharacterWalk,
  stepWalkPose,
  WALK_CAPSULE_RADIUS,
  WALK_CROUCH_EYE_HEIGHT,
  WALK_EYE_HEIGHT,
  walkBasis,
  type WalkRayHit,
  type WalkRaycastFn,
} from "@/utils/camera/walkController";
import { weldCoolingColor } from "@/viewport/api/threeWalkTools";
import {
  addWalkCutBox,
  clearWalkCutBoxes,
  getWalkCutBoxes,
  signedDistanceToCutBox,
} from "@/viewport/api/threeWalkCollision";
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
  assert.equal(defaultWalkSpeedForBounds(null), 5.0);
  assert.equal(defaultWalkSpeedForBounds([0, 0, 0, 1, 1, 1]), 5.0);
  assert.equal(defaultWalkSpeedForBounds([0, 0, 0, 500, 500, 500]), 15.0);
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
  assert.deepEqual(s1.pendingPose, { eye: [1, 2, 3], target: [2, 2, 3], animateMs: 250, navigationMode: "walk" });
  const v1 = s1.poseVersion;
  assert.deepEqual(useWalkModeStore.getState().consumePendingPose(), {
    eye: [1, 2, 3],
    target: [2, 2, 3],
    animateMs: 250,
    navigationMode: "walk",
  });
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

/** Helper: build a Z-up synthetic raycaster over horizontal deck rectangles and vertical walls. */
function makeWorldRaycast(spec: {
  decks?: readonly { minX: number; maxX: number; minY: number; maxY: number; z: number }[];
  wallsX?: readonly { x: number; minY: number; maxY: number; minZ: number; maxZ: number }[];
}): WalkRaycastFn {
  const decks = spec.decks ?? [];
  const wallsX = spec.wallsX ?? [];
  return (origin, dir, maxDist) => {
    const len = Math.hypot(dir[0], dir[1], dir[2]);
    if (!(len > 1e-9)) return null;
    const dx = dir[0] / len;
    const dy = dir[1] / len;
    const dz = dir[2] / len;
    let best: WalkRayHit | null = null;

    for (const d of decks) {
      if (Math.abs(dz) < 1e-9) continue;
      const t = (d.z - origin[2]) / dz;
      if (t < 1e-5 || t > maxDist) continue;
      const hx = origin[0] + dx * t;
      const hy = origin[1] + dy * t;
      if (hx >= d.minX && hx <= d.maxX && hy >= d.minY && hy <= d.maxY) {
        if (!best || t < best.distance) {
          best = { distance: t, point: [hx, hy, d.z], normal: [0, 0, dz < 0 ? 1 : -1] };
        }
      }
    }
    for (const w of wallsX) {
      if (Math.abs(dx) < 1e-9) continue;
      const t = (w.x - origin[0]) / dx;
      if (t < 1e-5 || t > maxDist) continue;
      const hy = origin[1] + dy * t;
      const hz = origin[2] + dz * t;
      if (hy >= w.minY && hy <= w.maxY && hz >= w.minZ && hz <= w.maxZ) {
        if (!best || t < best.distance) {
          best = { distance: t, point: [w.x, hy, hz], normal: [dx > 0 ? -1 : 1, 0, 0] };
        }
      }
    }
    return best;
  };
}

test("stepCharacterWalk stands on deck, falls off edge under gravity, and lands on lower deck", () => {
  const raycast = makeWorldRaycast({
    decks: [
      { minX: -5, maxX: 5, minY: -5, maxY: 2, z: 10 }, // upper deck ends at y = 2
      { minX: -5, maxX: 5, minY: -5, maxY: 15, z: 4 }, // lower deck 6 m below
    ],
  });
  const o = poseToWalkOrientation([0, 0, 10 + WALK_EYE_HEIGHT], [0, 5, 10 + WALK_EYE_HEIGHT], [0, 0, 1]);
  let st = createCharacterState([0, 0, 10 + WALK_EYE_HEIGHT], [0, 0, 1], true);

  // Stand still on upper deck -> stays grounded at z = 10
  let res = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast);
  st = res.state;
  assert.equal(st.grounded, true);
  assert.ok(Math.abs(st.feet[2] - 10) < 1e-4);

  // Walk forward past y = 2 until airborne (beyond foot sample radius)
  for (let i = 0; i < 40; i++) {
    res = stepCharacterWalk(st, o, { forward: true }, false, 1 / 60, 5.0, raycast);
    st = res.state;
  }
  assert.ok(st.feet[1] > 2.2);
  assert.equal(st.grounded, false);
  assert.ok(st.feet[2] < 10);
  assert.ok(st.verticalVel < 0);

  // Continue falling with no keys held -> lands cleanly on lower deck at z = 4 without tunneling
  for (let i = 0; i < 120; i++) {
    res = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast);
    st = res.state;
    if (st.grounded) break;
  }
  assert.equal(st.grounded, true);
  assert.ok(Math.abs(st.feet[2] - 4) < 1e-3);
  assert.equal(st.verticalVel, 0);
});

test("stepCharacterWalk jumps with Space, bumps overhead ceiling, and steps over low stiffener", () => {
  const raycast = makeWorldRaycast({
    decks: [
      { minX: -10, maxX: 10, minY: -10, maxY: 10, z: 0 },
      { minX: -10, maxX: 10, minY: 1.0, maxY: 3.0, z: 0.4 }, // 0.4 m tall stiffener / curb
      { minX: -10, maxX: 10, minY: -10, maxY: 0.5, z: 2.4 }, // low ceiling above y <= 0.5
    ],
  });
  const o = poseToWalkOrientation([0, -2, WALK_EYE_HEIGHT], [0, 5, WALK_EYE_HEIGHT], [0, 0, 1]);
  let st = createCharacterState([0, -2, WALK_EYE_HEIGHT], [0, 0, 1], true);

  // Jump under low ceiling -> rises then gets capped below ceiling and lands back on z = 0
  let res = stepCharacterWalk(st, o, {}, true, 1 / 60, 5.0, raycast);
  assert.equal(res.jumped, true);
  st = res.state;
  let peakZ = st.feet[2];
  for (let i = 0; i < 90; i++) {
    res = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast);
    st = res.state;
    if (st.feet[2] > peakZ) peakZ = st.feet[2];
    if (st.grounded && i > 5) break;
  }
  assert.ok(peakZ > 0.25 && peakZ < 0.9, `expected ceiling-capped apex, got ${peakZ}`);
  assert.equal(st.grounded, true);

  // Walk forward onto the 0.4 m stiffener -> smoothly steps up to z = 0.4
  st = createCharacterState([0, 0.7, WALK_EYE_HEIGHT], [0, 0, 1], true);
  for (let i = 0; i < 15; i++) {
    res = stepCharacterWalk(st, o, { forward: true }, false, 1 / 60, 5.0, raycast);
    st = res.state;
  }
  assert.equal(st.grounded, true);
  assert.ok(Math.abs(st.feet[2] - 0.4) < 1e-3, `expected step onto z=0.4, got ${st.feet[2]}`);
});

test("stepCharacterWalk blocks and slides along a vertical wall without clipping through", () => {
  const raycast = makeWorldRaycast({
    decks: [{ minX: -10, maxX: 10, minY: -10, maxY: 10, z: 0 }],
    wallsX: [{ x: 2.0, minY: -10, maxY: 10, minZ: 0, maxZ: 5 }],
  });
  // Looking diagonally toward +X and +Y into the wall at x = 2
  const o = poseToWalkOrientation([1.0, 0, WALK_EYE_HEIGHT], [3.0, 2.0, WALK_EYE_HEIGHT], [0, 0, 1]);
  let st = createCharacterState([1.0, 0, WALK_EYE_HEIGHT], [0, 0, 1], true);
  for (let i = 0; i < 60; i++) {
    st = stepCharacterWalk(st, o, { forward: true }, false, 1 / 60, 5.0, raycast).state;
  }
  assert.ok(st.feet[0] <= 2.0 - WALK_CAPSULE_RADIUS + 1e-2, `clipped into wall: x=${st.feet[0]}`);
  assert.ok(st.feet[1] > 1.5, `expected sliding along +Y, got y=${st.feet[1]}`);
});

test("pickWalkSpawnPose lands on deck via view ray or model bounds, and returns null on empty scene", () => {
  const raycast = makeWorldRaycast({
    decks: [{ minX: 0, maxX: 10, minY: 0, maxY: 10, z: 5 }],
  });
  const bounds = [0, 0, 0, 10, 10, 5] as const;

  // Overview camera looking at deck center (5, 5, 5)
  const hitView = pickWalkSpawnPose([-10, -10, 20], [5, 5, 5], [0, 0, 1], bounds, raycast);
  assert.ok(hitView);
  assert.ok(Math.abs(hitView.eye[2] - (5 + WALK_EYE_HEIGHT)) < 1e-4);

  // Camera looking away into open sky -> falls back to dropping onto top deck above model center
  const hitFallback = pickWalkSpawnPose([-50, -50, 20], [-60, -60, 30], [0, 0, 1], bounds, raycast);
  assert.ok(hitFallback);
  assert.ok(Math.abs(hitFallback.eye[0] - 5) < 1e-4);
  assert.ok(Math.abs(hitFallback.eye[2] - (5 + WALK_EYE_HEIGHT)) < 1e-4);

  // Empty scene -> returns null so controller falls back to Fly mode
  const empty = pickWalkSpawnPose([0, 0, 10], [10, 0, 10], [0, 0, 1], null, () => null);
  assert.equal(empty, null);
});

test("pegmanDropPose nudges feet off a vertical wall normal and isFellBelowBounds detects falling off", () => {
  const wallDrop = pegmanDropPose([2, 0, 5], [0, 0, 8], [2, 0, 5], [0, 0, 1], null, WALK_EYE_HEIGHT, [-1, 0, 0]);
  assert.ok(wallDrop.eye[0] < 2 - WALK_CAPSULE_RADIUS);

  assert.equal(isFellBelowBounds([0, 0, -5], [0, 0, 1], [0, 0, 0, 10, 10, 10], 20), false);
  assert.equal(isFellBelowBounds([0, 0, -25], [0, 0, 1], [0, 0, 0, 10, 10, 10], 20), true);
});

test("stepCharacterWalk blocks 0.65 m deck girder, blocks standing under 1.55 m overhead beam, and allows crouching underneath", () => {
  // Deck at z = 0; 0.65 m tall girder at x = 2.0 (z in [0, 0.65]); low overhead beam at x = -2.0 (z in [1.45, 2.2])
  const raycast = makeWorldRaycast({
    decks: [
      { minX: -10, maxX: 10, minY: -10, maxY: 10, z: 0 },
      { minX: -3.5, maxX: -1.5, minY: -10, maxY: 10, z: 1.45 }, // soffit of overhead girder
    ],
    wallsX: [
      { x: 2.0, minY: -10, maxY: 10, minZ: 0, maxZ: 0.65 },
      { x: -2.0, minY: -10, maxY: 10, minZ: 1.45, maxZ: 2.2 },
    ],
  });

  // 1) Walking toward the 0.65 m deck girder at x = 2.0 -> blocked at 0.58 m probe
  const oPlusX = poseToWalkOrientation([0.5, 0, WALK_EYE_HEIGHT], [3.0, 0, WALK_EYE_HEIGHT], [0, 0, 1]);
  let st = createCharacterState([0.5, 0, WALK_EYE_HEIGHT], [0, 0, 1], true);
  for (let i = 0; i < 40; i++) {
    st = stepCharacterWalk(st, oPlusX, { forward: true }, false, 1 / 60, 5.0, raycast).state;
  }
  assert.ok(st.feet[0] <= 2.0 - WALK_CAPSULE_RADIUS + 1e-2, `walked through 0.65 m girder: x=${st.feet[0]}`);

  // 2) Walking standing toward the 1.45 m overhead beam at x = -2.0 -> blocked at 1.65 m head probe
  const oMinusX = poseToWalkOrientation([-0.5, 0, WALK_EYE_HEIGHT], [-4.0, 0, WALK_EYE_HEIGHT], [0, 0, 1]);
  st = createCharacterState([-0.5, 0, WALK_EYE_HEIGHT], [0, 0, 1], true);
  for (let i = 0; i < 40; i++) {
    st = stepCharacterWalk(st, oMinusX, { forward: true }, false, 1 / 60, 5.0, raycast).state;
  }
  assert.ok(st.feet[0] >= -2.0 + WALK_CAPSULE_RADIUS - 1e-2, `walked standing through 1.45 m overhead beam: x=${st.feet[0]}`);

  // 3) Crouching passes cleanly underneath the 1.45 m overhead beam and stays crouched beneath its soffit
  for (let i = 0; i < 25; i++) {
    st = stepCharacterWalk(st, oMinusX, { forward: true, crouch: true }, false, 1 / 60, 5.0, raycast).state;
  }
  assert.ok(st.feet[0] < -2.3, `expected to duck under overhead beam, got x=${st.feet[0]}`);
  assert.ok((st.eyeHeight ?? WALK_EYE_HEIGHT) < WALK_CROUCH_EYE_HEIGHT + 0.05);

  // Releasing crouch while directly under the 1.45 m soffit keeps crouching automatically!
  const underSoffit = stepCharacterWalk(st, oMinusX, { crouch: false }, false, 1 / 60, 5.0, raycast).state;
  assert.equal(underSoffit.crouching, true);

  // measureHeadroom reports 1.45 m under the soffit and null in open sky
  const hrUnder = measureHeadroom([-2.5, 0, 0], [0, 0, 1], raycast);
  assert.ok(hrUnder !== null && Math.abs(hrUnder - 1.45) < 1e-4);
  assert.equal(measureHeadroom([0, 0, 0], [0, 0, 1], raycast), null);
});

test("weldCoolingColor transitions smoothly from white-hot molten through orange/red to dark cooled weld metal", () => {
  const hot = weldCoolingColor(0);
  const orange = weldCoolingColor(0.2);
  const red = weldCoolingColor(0.5);
  const cool = weldCoolingColor(1.0);
  assert.ok(hot[0] > 0.95 && hot[1] > 0.9 && hot[2] > 0.7); // incandescent white-yellow
  assert.ok(orange[0] > 0.95 && orange[1] < 0.7 && orange[2] < 0.2); // molten orange
  assert.ok(red[0] > 0.5 && red[1] < 0.2 && red[2] < 0.1); // cherry red
  assert.ok(cool[0] < 0.35 && cool[1] < 0.35 && cool[2] < 0.35); // dark cooled weld slag
});

test("stepCharacterWalk carries horizontal walking momentum while jumping and falls through a hidden deck plate", () => {
  let plateVisible = true;
  const raycast: WalkRaycastFn = (origin, dir, maxDist) => {
    const base = makeWorldRaycast({
      decks: [
        ...(plateVisible ? [{ minX: -5, maxX: 5, minY: -5, maxY: 15, z: 10 }] : []),
        { minX: -5, maxX: 5, minY: -5, maxY: 15, z: 4 },
      ],
    });
    return base(origin, dir, maxDist);
  };

  const o = poseToWalkOrientation([0, 0, 10 + WALK_EYE_HEIGHT], [0, 5, 10 + WALK_EYE_HEIGHT], [0, 0, 1]);
  let st = createCharacterState([0, 0, 10 + WALK_EYE_HEIGHT], [0, 0, 1], true);

  // Walk forward for 10 frames then jump (releasing W on takeoff) -> still travels forward while airborne!
  for (let i = 0; i < 10; i++) {
    st = stepCharacterWalk(st, o, { forward: true }, false, 1 / 60, 5.0, raycast).state;
  }
  const yAtTakeoff = st.feet[1];
  const jumpStep = stepCharacterWalk(st, o, { forward: true }, true, 1 / 60, 5.0, raycast);
  assert.equal(jumpStep.jumped, true);
  st = jumpStep.state;
  for (let i = 0; i < 30; i++) {
    st = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast).state;
  }
  assert.ok(st.feet[1] > yAtTakeoff + 1.5, `expected forward momentum during jump, got dy=${st.feet[1] - yAtTakeoff}`);

  // Hide the deck plate underneath -> character immediately falls down to the lower deck at z = 4
  for (let i = 0; i < 60 && !st.grounded; i++) {
    st = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast).state;
  }
  assert.equal(st.grounded, true);
  assert.ok(Math.abs(st.feet[2] - 10) < 1e-3);

  plateVisible = false;
  for (let i = 0; i < 120; i++) {
    st = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast).state;
    if (st.grounded && st.feet[2] < 6) break;
  }
  assert.equal(st.grounded, true);
  assert.ok(Math.abs(st.feet[2] - 4) < 1e-3, `expected fall onto lower deck z=4, got ${st.feet[2]}`);
});

test("stepCharacterWalk keeps moving forward continuously while holding W across an entire jump and landing", () => {
  const raycast = makeWorldRaycast({
    decks: [{ minX: -10, maxX: 10, minY: -5, maxY: 50, z: 0 }],
  });
  const o = poseToWalkOrientation([0, 0, WALK_EYE_HEIGHT], [0, 10, WALK_EYE_HEIGHT], [0, 0, 1]);
  let st = createCharacterState([0, 0, WALK_EYE_HEIGHT], [0, 0, 1], true);

  let prevY = st.feet[1];
  let sawAirborne = false;
  let landedAfterJump = false;
  for (let i = 0; i < 90; i++) {
    const jumpNow = i === 10;
    const res = stepCharacterWalk(st, o, { forward: true }, jumpNow, 1 / 60, 5.0, raycast);
    st = res.state;
    // Must advance forward on EVERY single frame while holding W — takeoff, airborne, and landing!
    assert.ok(st.feet[1] > prevY + 0.05, `stalled at frame ${i}: dy=${st.feet[1] - prevY}`);
    prevY = st.feet[1];
    if (i > 10 && !st.grounded) sawAirborne = true;
    if (sawAirborne && st.grounded) landedAfterJump = true;
  }
  assert.equal(sawAirborne, true);
  assert.equal(landedAfterJump, true);
});

test("straight rectangular walk cut boxes have sharp 90-degree edges and store state cleans up on exit", () => {
  clearWalkCutBoxes();
  assert.equal(getWalkCutBoxes().length, 0);
  // Straight vertical wall cut at (5, 0, 1) facing -X, Z-up, half extents 0.5 x 0.6 x 0.3
  addWalkCutBox([5, 0, 1], [-1, 0, 0], [0, 0, 1], [0.5, 0.6, 0.3], 10.0);
  assert.equal(getWalkCutBoxes().length, 1);
  const box = getWalkCutBoxes()[0];
  // Corner at (+0.45 along wall Y, +0.55 along Z) is INSIDE a rectangle (would be OUTSIDE a 0.5 radius circle!)
  assert.ok(signedDistanceToCutBox(5, 0.45, 1.55, box) < 0);
  // Just outside the straight vertical edge (+0.52 along Y) is OUTSIDE
  assert.ok(signedDistanceToCutBox(5, 0.52, 1.0, box) > 0);
  clearWalkCutBoxes();
  assert.equal(getWalkCutBoxes().length, 0);

  const st = useWalkModeStore.getState();
  st.enter();
  st.setActiveTool("grind");
  st.toggleWeldingMask();
  st.setArcActive(true);
  assert.equal(useWalkModeStore.getState().activeTool, "grind");
  assert.equal(useWalkModeStore.getState().weldingMaskOn, true);
  assert.equal(useWalkModeStore.getState().arcActive, true);
  st.exit();
  assert.equal(useWalkModeStore.getState().weldingMaskOn, false);
  assert.equal(useWalkModeStore.getState().arcActive, false);
  assert.equal(useWalkModeStore.getState().activeTool, "none");
});

test("stepCharacterWalk supports crouch-walk, crouch-run, sprint, and carries momentum when W dips on jump takeoff", () => {
  const raycast = makeWorldRaycast({
    decks: [{ minX: -10, maxX: 10, minY: -5, maxY: 60, z: 0 }],
  });
  const o = poseToWalkOrientation([0, 0, WALK_EYE_HEIGHT], [0, 10, WALK_EYE_HEIGHT], [0, 0, 1]);

  // Crouch-walk vs crouch-run vs full sprint speeds
  const sBase = createCharacterState([0, 0, WALK_EYE_HEIGHT], [0, 0, 1], true);
  const cw = stepCharacterWalk(sBase, o, { forward: true, crouch: true }, false, 0.05, 5.0, raycast).state;
  const cr = stepCharacterWalk(sBase, o, { forward: true, crouch: true, sprint: true }, false, 0.05, 5.0, raycast).state;
  const sp = stepCharacterWalk(sBase, o, { forward: true, sprint: true }, false, 0.05, 5.0, raycast).state;
  assert.ok(cw.feet[1] > 0.1 && cr.feet[1] > cw.feet[1] * 1.8 && sp.feet[1] > cr.feet[1] * 2.0);

  // TeamViewer-style key dip: walk forward, W drops for 1 frame, then Space pressed -> still jumps forward!
  let st = createCharacterState([0, 0, WALK_EYE_HEIGHT], [0, 0, 1], true);
  for (let i = 0; i < 6; i++) {
    st = stepCharacterWalk(st, o, { forward: true }, false, 1 / 60, 5.0, raycast).state;
  }
  st = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast).state; // brief 1-frame dip
  const yBeforeJump = st.feet[1];
  const j = stepCharacterWalk(st, o, {}, true, 1 / 60, 5.0, raycast);
  assert.equal(j.jumped, true);
  st = j.state;
  for (let i = 0; i < 25; i++) {
    st = stepCharacterWalk(st, o, {}, false, 1 / 60, 5.0, raycast).state;
  }
  assert.ok(st.feet[1] > yBeforeJump + 1.5, `expected forward carry after 1-frame W dip, got dy=${st.feet[1] - yBeforeJump}`);
});

test("stepCharacterWalk supports diagonal W+D, W+A, S+D, S+A walking, sprinting, crouching, and jumping", () => {
  const raycast = makeWorldRaycast({
    decks: [{ minX: -30, maxX: 30, minY: -30, maxY: 30, z: 0 }],
  });
  // Looking along +Y in Z-up -> forward = +Y, right = +X
  const o = poseToWalkOrientation([0, 0, WALK_EYE_HEIGHT], [0, 10, WALK_EYE_HEIGHT], [0, 0, 1]);
  const s0 = createCharacterState([0, 0, WALK_EYE_HEIGHT], [0, 0, 1], true);

  // W + D moves equally along +X and +Y at normalized speed
  const wd = stepCharacterWalk(s0, o, { forward: true, right: true }, false, 0.05, 5.0, raycast).state;
  assert.ok(wd.feet[0] > 0.15 && wd.feet[1] > 0.15);
  assert.ok(Math.abs(wd.feet[0] - wd.feet[1]) < 1e-5);
  assert.ok(Math.abs(Math.hypot(wd.feet[0], wd.feet[1]) - 0.25) < 1e-4);

  // W + A moves along -X and +Y
  const wa = stepCharacterWalk(s0, o, { forward: true, left: true }, false, 0.05, 5.0, raycast).state;
  assert.ok(wa.feet[0] < -0.15 && wa.feet[1] > 0.15);

  // S + D moves along +X and -Y
  const sd = stepCharacterWalk(s0, o, { backward: true, right: true }, false, 0.05, 5.0, raycast).state;
  assert.ok(sd.feet[0] > 0.15 && sd.feet[1] < -0.15);

  // S + A moves along -X and -Y
  const sa = stepCharacterWalk(s0, o, { backward: true, left: true }, false, 0.05, 5.0, raycast).state;
  assert.ok(sa.feet[0] < -0.15 && sa.feet[1] < -0.15);

  // Store crouch / sprint toggles reset cleanly on exit
  const store = useWalkModeStore.getState();
  store.enter();
  store.toggleCrouch();
  store.toggleSprint();
  assert.equal(useWalkModeStore.getState().crouchToggled, true);
  assert.equal(useWalkModeStore.getState().sprintToggled, true);
  store.exit();
  assert.equal(useWalkModeStore.getState().crouchToggled, false);
  assert.equal(useWalkModeStore.getState().sprintToggled, false);
});
