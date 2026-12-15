// Pure first-person walk/fly camera math — no Three.js, fully unit-testable, and supports
// both Y-up (standard glTF/Three.js) and Z-up world frames by reading `up` from `CameraPose`.

import { clampWalkSpeed } from "@/state/walkModeStore";

export type Vec3 = [number, number, number];

export interface WalkOrientation {
  /** Azimuth in radians around the world up axis (0 = along refForward). */
  yaw: number;
  /** Elevation in radians above the horizontal plane, clamped to [-MAX_PITCH, +MAX_PITCH]. */
  pitch: number;
  /** World up axis as a unit vector (e.g. [0, 1, 0] or [0, 0, 1]). */
  up: Vec3;
}

export interface WalkKeys {
  forward?: boolean;
  backward?: boolean;
  left?: boolean;
  right?: boolean;
  up?: boolean;
  down?: boolean;
  sprint?: boolean;
  slow?: boolean;
  crouch?: boolean;
}

export const MAX_PITCH = (89 * Math.PI) / 180;
export const LOOK_DISTANCE = 1.0;
export const SPRINT_FACTOR = 3.0;
export const SLOW_FACTOR = 0.25;
export const CROUCH_SPEED_FACTOR = 0.55;
export const CROUCH_SPRINT_FACTOR = 1.15;
/** How long recent ground horizontal velocity is remembered so jumping right after a brief key dip
 *  (e.g. remote desktop / TeamViewer key drop) still jumps cleanly forward. */
const JUMP_MOMENTUM_MEMORY_S = 0.18;
/** Default standing eye height above a surface (metres). */
export const WALK_EYE_HEIGHT = 1.7;
/** Crouched eye height (0.80 m lower than standing — unmistakable duck under low overhead girders). */
export const WALK_CROUCH_EYE_HEIGHT = 0.9;
/** Unreal-Engine-style character physics constants (SI units: metres, seconds). */
export const WALK_GRAVITY = 9.81;
export const WALK_JUMP_VELOCITY = 4.6;
export const WALK_STEP_HEIGHT = 0.55;
export const WALK_STEP_DOWN = 0.35;
export const WALK_CAPSULE_RADIUS = 0.3;
export const WALK_COYOTE_TIME = 0.12;
export const WALK_MAX_FALL_SPEED = 45.0;
export const WALK_MIN_FLOOR_DOT = 0.45;
export const WALK_FOOT_SAMPLE_RADIUS = 0.06;

export interface WalkRayHit {
  distance: number;
  point: readonly [number, number, number];
  normal: readonly [number, number, number];
}

export type WalkRaycastFn = (
  origin: Vec3,
  direction: Vec3,
  maxDistance: number,
) => WalkRayHit | null;

export interface CharacterState {
  feet: Vec3;
  verticalVel: number;
  grounded: boolean;
  coyoteTimer: number;
  lastSafeFeet: Vec3;
  /** Horizontal world velocity (m/s) — preserves walking momentum across jumps. */
  horizVel?: Vec3;
  /** Most recent non-zero ground horizontal velocity (m/s) + remaining memory timer (s). */
  recentMoveVel?: Vec3;
  recentMoveTimer?: number;
  /** Current smoothed eye height above feet (interpolates between standing 1.7 m and crouched 1.05 m). */
  eyeHeight?: number;
  /** True while actively crouched or kept crouched by a low overhead girder. */
  crouching?: boolean;
}

export function createCharacterState(
  eye: readonly [number, number, number],
  upVec: readonly [number, number, number],
  grounded = false,
): CharacterState {
  const up = normalize(upVec);
  const feet: Vec3 = [
    eye[0] - up[0] * WALK_EYE_HEIGHT,
    eye[1] - up[1] * WALK_EYE_HEIGHT,
    eye[2] - up[2] * WALK_EYE_HEIGHT,
  ];
  return {
    feet,
    verticalVel: 0,
    grounded,
    coyoteTimer: grounded ? WALK_COYOTE_TIME : 0,
    lastSafeFeet: [...feet],
    horizVel: [0, 0, 0],
    recentMoveVel: [0, 0, 0],
    recentMoveTimer: 0,
    eyeHeight: WALK_EYE_HEIGHT,
    crouching: false,
  };
}

function normalize(v: readonly [number, number, number]): Vec3 {
  const len = Math.hypot(v[0], v[1], v[2]);
  if (!(len > 1e-9)) return [0, 1, 0];
  return [v[0] / len, v[1] / len, v[2] / len];
}

function cross(a: readonly [number, number, number], b: readonly [number, number, number]): Vec3 {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

function dot(a: readonly [number, number, number], b: readonly [number, number, number]): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

/** Stable horizontal reference axes `(refForward, refRight)` perpendicular to `up`.
 *  - Y-up `[0, 1, 0]` -> `refForward = [0, 0, -1]`, `refRight = [1, 0, 0]` (right-handed).
 *  - Z-up `[0, 0, 1]` -> `refForward = [0, 1, 0]`, `refRight = [1, 0, 0]` (right-handed). */
function referenceAxes(up: Vec3): { refForward: Vec3; refRight: Vec3 } {
  const isZUp = Math.abs(up[2]) > Math.abs(up[1]) && Math.abs(up[2]) > Math.abs(up[0]);
  const seed: Vec3 = isZUp ? [1, 0, 0] : [1, 0, 0];
  // Project seed perpendicular to up.
  const d = dot(seed, up);
  let refRight: Vec3 = [seed[0] - d * up[0], seed[1] - d * up[1], seed[2] - d * up[2]];
  if (Math.hypot(refRight[0], refRight[1], refRight[2]) < 1e-6) {
    refRight = normalize(cross([0, 0, 1], up));
  } else {
    refRight = normalize(refRight);
  }
  const refForward = normalize(cross(up, refRight));
  return { refForward, refRight };
}

export function clampPitch(pitch: number): number {
  return Math.max(-MAX_PITCH, Math.min(MAX_PITCH, pitch));
}

/** Extract `(yaw, pitch, up)` from a `CameraPose`. */
export function poseToWalkOrientation(
  eye: readonly [number, number, number],
  target: readonly [number, number, number],
  upVec: readonly [number, number, number],
): WalkOrientation {
  const up = normalize(upVec);
  const { refForward, refRight } = referenceAxes(up);
  const rawFwd: Vec3 = [target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]];
  const len = Math.hypot(rawFwd[0], rawFwd[1], rawFwd[2]);
  if (!(len > 1e-9)) return { yaw: 0, pitch: 0, up };
  const fwd: Vec3 = [rawFwd[0] / len, rawFwd[1] / len, rawFwd[2] / len];
  const sinPitch = Math.max(-1, Math.min(1, dot(fwd, up)));
  const pitch = clampPitch(Math.asin(sinPitch));
  const fProj = dot(fwd, refForward);
  const rProj = dot(fwd, refRight);
  const yaw = Math.hypot(fProj, rProj) > 1e-9 ? Math.atan2(rProj, fProj) : 0;
  return { yaw, pitch, up };
}

/** Compute the camera basis vectors for a given walk orientation. */
export function walkBasis(o: WalkOrientation): {
  forward: Vec3;
  horizForward: Vec3;
  right: Vec3;
  up: Vec3;
} {
  const { refForward, refRight } = referenceAxes(o.up);
  const cosY = Math.cos(o.yaw);
  const sinY = Math.sin(o.yaw);
  const horizForward: Vec3 = normalize([
    refForward[0] * cosY + refRight[0] * sinY,
    refForward[1] * cosY + refRight[1] * sinY,
    refForward[2] * cosY + refRight[2] * sinY,
  ]);
  const right: Vec3 = normalize(cross(horizForward, o.up));
  const cosP = Math.cos(o.pitch);
  const sinP = Math.sin(o.pitch);
  const forward: Vec3 = normalize([
    horizForward[0] * cosP + o.up[0] * sinP,
    horizForward[1] * cosP + o.up[1] * sinP,
    horizForward[2] * cosP + o.up[2] * sinP,
  ]);
  return { forward, horizForward, right, up: o.up };
}

/** Apply mouse movement `(dx, dy)` in CSS pixels to `(yaw, pitch)`.
 *  Drag right / move right turns camera right (+yaw); drag up / move up looks up (+pitch). */
export function applyLookDelta(
  o: WalkOrientation,
  dx: number,
  dy: number,
  sensitivity = 0.003,
): WalkOrientation {
  return {
    yaw: o.yaw + dx * sensitivity,
    pitch: clampPitch(o.pitch - dy * sensitivity),
    up: o.up,
  };
}

/** Advance camera `eye` by one frame `dt` (seconds) given held `keys` and base `speed` (m/s).
 *  Returns updated `{ eye, target, moved }`. */
export function stepWalkPose(
  eye: readonly [number, number, number],
  orientation: WalkOrientation,
  keys: WalkKeys,
  dt: number,
  speed: number,
): { eye: Vec3; target: Vec3; moved: boolean } {
  const { forward, horizForward, right, up } = walkBasis(orientation);
  const f = (keys.forward ? 1 : 0) - (keys.backward ? 1 : 0);
  const r = (keys.right ? 1 : 0) - (keys.left ? 1 : 0);
  const u = (keys.up ? 1 : 0) - (keys.down ? 1 : 0);

  let vx = horizForward[0] * f + right[0] * r + up[0] * u;
  let vy = horizForward[1] * f + right[1] * r + up[1] * u;
  let vz = horizForward[2] * f + right[2] * r + up[2] * u;
  const mag = Math.hypot(vx, vy, vz);

  if (mag < 1e-9 || dt <= 0) {
    const nextEye: Vec3 = [eye[0], eye[1], eye[2]];
    const target: Vec3 = [
      nextEye[0] + forward[0] * LOOK_DISTANCE,
      nextEye[1] + forward[1] * LOOK_DISTANCE,
      nextEye[2] + forward[2] * LOOK_DISTANCE,
    ];
    return { eye: nextEye, target, moved: false };
  }

  // Normalize diagonal travel so W+D moves at the same speed as W alone.
  vx /= mag;
  vy /= mag;
  vz /= mag;
  const mult = keys.sprint ? SPRINT_FACTOR : keys.slow ? SLOW_FACTOR : 1.0;
  const dist = speed * mult * Math.min(dt, 0.1);
  const nextEye: Vec3 = [eye[0] + vx * dist, eye[1] + vy * dist, eye[2] + vz * dist];
  const target: Vec3 = [
    nextEye[0] + forward[0] * LOOK_DISTANCE,
    nextEye[1] + forward[1] * LOOK_DISTANCE,
    nextEye[2] + forward[2] * LOOK_DISTANCE,
  ];
  return { eye: nextEye, target, moved: true };
}

/** Pick a comfortable starting walk speed (m/s) from the loaded model's bounding box. */
export function defaultWalkSpeedForBounds(
  bounds: readonly [number, number, number, number, number, number] | null,
): number {
  if (!bounds) return 5.0;
  const diag = Math.hypot(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]);
  if (!Number.isFinite(diag) || diag <= 0) return 5.0;
  return clampWalkSpeed(Math.min(15.0, Math.max(5.0, Math.round(diag * 0.08 * 10) / 10)));
}

/** Project `v` onto the horizontal plane perpendicular to unit `up`, normalized, or null if degenerate. */
function horizontalDirection(v: readonly [number, number, number], up: Vec3): Vec3 | null {
  const alongUp = dot(v, up);
  const hx = v[0] - alongUp * up[0];
  const hy = v[1] - alongUp * up[1];
  const hz = v[2] - alongUp * up[2];
  const len = Math.hypot(hx, hy, hz);
  if (!(len > 1e-4)) return null;
  return [hx / len, hy / len, hz / len];
}

/**
 * Compute the standing first-person `{ eye, target }` pose when Pegman is dropped onto `hitWorld`.
 *
 * - Places `eye` at `hitWorld + up * eyeHeight` (default 1.7 m above the surface).
 * - Keeps the horizon level (`pitch = 0`) and looks in the overview camera's horizontal direction
 *   toward the drop point — falling back to looking toward the model center (or `refForward`)
 *   when dropping from a straight-down top view.
 */
export function pegmanDropPose(
  hitWorld: readonly [number, number, number],
  cameraEye: readonly [number, number, number],
  cameraTarget: readonly [number, number, number],
  upVec: readonly [number, number, number],
  modelBounds: readonly [number, number, number, number, number, number] | null = null,
  eyeHeight: number = WALK_EYE_HEIGHT,
  hitNormal: readonly [number, number, number] | null = null,
): { eye: Vec3; target: Vec3 } {
  const up = normalize(upVec);
  // If dropped onto a steep/vertical wall, nudge feet slightly off the wall so the camera never clips inside it.
  let baseX = hitWorld[0];
  let baseY = hitWorld[1];
  let baseZ = hitWorld[2];
  if (hitNormal) {
    const n = normalize(hitNormal);
    if (dot(n, up) < WALK_MIN_FLOOR_DOT) {
      const push = horizontalDirection(n, up);
      if (push) {
        baseX += push[0] * (WALK_CAPSULE_RADIUS + 0.05);
        baseY += push[1] * (WALK_CAPSULE_RADIUS + 0.05);
        baseZ += push[2] * (WALK_CAPSULE_RADIUS + 0.05);
      }
    }
  }
  const eye: Vec3 = [
    baseX + up[0] * eyeHeight,
    baseY + up[1] * eyeHeight,
    baseZ + up[2] * eyeHeight,
  ];

  // 1) Horizontal direction from overview camera to the dropped surface point
  let horiz = horizontalDirection(
    [hitWorld[0] - cameraEye[0], hitWorld[1] - cameraEye[1], hitWorld[2] - cameraEye[2]],
    up,
  );
  // 2) Fallback: camera's own horizontal view direction
  if (!horiz) {
    horiz = horizontalDirection(
      [cameraTarget[0] - cameraEye[0], cameraTarget[1] - cameraEye[1], cameraTarget[2] - cameraEye[2]],
      up,
    );
  }
  // 3) Fallback (e.g. straight-down top view): look horizontally toward the model center
  if (!horiz && modelBounds) {
    const cx = 0.5 * (modelBounds[0] + modelBounds[3]);
    const cy = 0.5 * (modelBounds[1] + modelBounds[4]);
    const cz = 0.5 * (modelBounds[2] + modelBounds[5]);
    horiz = horizontalDirection([cx - hitWorld[0], cy - hitWorld[1], cz - hitWorld[2]], up);
  }
  // 4) Final fallback: canonical horizontal forward axis
  if (!horiz) {
    horiz = referenceAxes(up).refForward;
  }

  const target: Vec3 = [
    eye[0] + horiz[0] * LOOK_DISTANCE,
    eye[1] + horiz[1] * LOOK_DISTANCE,
    eye[2] + horiz[2] * LOOK_DISTANCE,
  ];
  return { eye, target };
}

/**
 * Build world-space line/point buffers for the 3D Pegman landing preview marker:
 * - `ringSegments`: concentric circular landing pad + small centre cross in the horizontal plane
 * - `stemSegments`: vertical `eyeHeight` pole showing standing eye elevation
 * - `eyePoint`: 3-float point at the top of the pole (standing eye level)
 */
export function pegmanDropOverlayGeometry(
  hitWorld: readonly [number, number, number],
  upVec: readonly [number, number, number],
  radius = 0.55,
  eyeHeight: number = WALK_EYE_HEIGHT,
  segments = 24,
): { ringSegments: Float32Array; stemSegments: Float32Array; eyePoint: Float32Array } {
  const up = normalize(upVec);
  const { refForward, refRight } = referenceAxes(up);
  // Lift the ring 2 cm above the surface to avoid z-fighting with coplanar deck plates.
  const lift = 0.02;
  const cx = hitWorld[0] + up[0] * lift;
  const cy = hitWorld[1] + up[1] * lift;
  const cz = hitWorld[2] + up[2] * lift;

  const innerRadius = radius * 0.42;
  // Outer ring (segments) + inner ring (segments) + 2 crosshair segments
  const ring = new Float32Array((segments * 2 + 2) * 6);
  let k = 0;

  const writeRing = (r: number) => {
    for (let i = 0; i < segments; i++) {
      const a0 = (i / segments) * Math.PI * 2;
      const a1 = ((i + 1) / segments) * Math.PI * 2;
      const c0 = Math.cos(a0) * r;
      const s0 = Math.sin(a0) * r;
      const c1 = Math.cos(a1) * r;
      const s1 = Math.sin(a1) * r;
      ring[k++] = cx + refRight[0] * c0 + refForward[0] * s0;
      ring[k++] = cy + refRight[1] * c0 + refForward[1] * s0;
      ring[k++] = cz + refRight[2] * c0 + refForward[2] * s0;
      ring[k++] = cx + refRight[0] * c1 + refForward[0] * s1;
      ring[k++] = cy + refRight[1] * c1 + refForward[1] * s1;
      ring[k++] = cz + refRight[2] * c1 + refForward[2] * s1;
    }
  };
  writeRing(radius);
  writeRing(innerRadius);

  const crossR = innerRadius * 0.65;
  ring[k++] = cx - refRight[0] * crossR;
  ring[k++] = cy - refRight[1] * crossR;
  ring[k++] = cz - refRight[2] * crossR;
  ring[k++] = cx + refRight[0] * crossR;
  ring[k++] = cy + refRight[1] * crossR;
  ring[k++] = cz + refRight[2] * crossR;
  ring[k++] = cx - refForward[0] * crossR;
  ring[k++] = cy - refForward[1] * crossR;
  ring[k++] = cz - refForward[2] * crossR;
  ring[k++] = cx + refForward[0] * crossR;
  ring[k++] = cy + refForward[1] * crossR;
  ring[k++] = cz + refForward[2] * crossR;

  const ex = hitWorld[0] + up[0] * eyeHeight;
  const ey = hitWorld[1] + up[1] * eyeHeight;
  const ez = hitWorld[2] + up[2] * eyeHeight;
  const stemSegments = new Float32Array([cx, cy, cz, ex, ey, ez]);
  const eyePoint = new Float32Array([ex, ey, ez]);
  return { ringSegments: ring, stemSegments, eyePoint };
}

/**
 * Step Unreal-Engine-style first-person character physics for one frame `dt`:
 * - Horizontal WASD/Arrow movement with multi-height wall collision & smooth wall sliding
 *   (clears low stiffeners/curbs up to `WALK_STEP_HEIGHT`, passes cleanly through door openings).
 * - Jumping with Space (includes brief coyote time right after stepping off an edge).
 * - Gravity & falling when walking off deck edges, landing cleanly on lower decks via a swept
 *   anti-tunneling downward cast + foot-perimeter fallback across thin plate seams.
 * - Overhead ceiling collision when jumping under a deck.
 */
export function stepCharacterWalk(
  state: CharacterState,
  orientation: WalkOrientation,
  keys: WalkKeys,
  jumpRequested: boolean,
  dt: number,
  speed: number,
  raycast: WalkRaycastFn,
): { state: CharacterState; eye: Vec3; target: Vec3; jumped: boolean } {
  const clampedDt = Math.min(Math.max(dt, 0), 0.05);
  const { forward, horizForward, right, up } = walkBasis(orientation);

  let fx = state.feet[0];
  let fy = state.feet[1];
  let fz = state.feet[2];

  // 0) Crouch state: stay crouched if the user holds crouch OR if a low overhead girder blocks standing up.
  let wantCrouch = !!keys.crouch;
  if (!wantCrouch && state.crouching) {
    const standCheck = raycast(
      [
        fx + up[0] * (WALK_CROUCH_EYE_HEIGHT - 0.05),
        fy + up[1] * (WALK_CROUCH_EYE_HEIGHT - 0.05),
        fz + up[2] * (WALK_CROUCH_EYE_HEIGHT - 0.05),
      ],
      up,
      WALK_EYE_HEIGHT - WALK_CROUCH_EYE_HEIGHT + 0.2,
    );
    if (standCheck) wantCrouch = true;
  }
  const prevEyeHeight = state.eyeHeight ?? WALK_EYE_HEIGHT;
  const targetEyeHeight = wantCrouch ? WALK_CROUCH_EYE_HEIGHT : WALK_EYE_HEIGHT;
  const blend = clampedDt > 0 ? Math.min(1, clampedDt * 14) : 1;
  const eyeHeight = prevEyeHeight + (targetEyeHeight - prevEyeHeight) * blend;

  // 1) Jump & coyote time FIRST so takeoff immediately enters airborne momentum state
  //    (prevents zeroing horizontal speed if W dipped on the exact frame Space was pressed).
  const wasGrounded = state.grounded;
  let verticalVel = state.verticalVel;
  let grounded = wasGrounded;
  let coyoteTimer = wasGrounded ? WALK_COYOTE_TIME : Math.max(0, state.coyoteTimer - clampedDt);
  let lastSafeFeet: Vec3 = [...state.lastSafeFeet];
  let jumped = false;

  if (jumpRequested && (wasGrounded || coyoteTimer > 0)) {
    verticalVel = WALK_JUMP_VELOCITY;
    grounded = false;
    coyoteTimer = 0;
    jumped = true;
  }

  // 2) Horizontal movement + wall/girder collision / sliding (2 passes handle interior corners smoothly).
  //    Probes at 0.58 m (just above step-up height -> catches 0.60+ m deck girders),
  //    1.05 m (waist/crouch head), and 1.65 m (standing head -> catches low overhead girders).
  //    On ground: snappy direct velocity (supports crouch-walk & crouch-run); while airborne:
  //    carries takeoff horizontal momentum cleanly across the jump arc + full WASD air control.
  const fInput = (keys.forward ? 1 : 0) - (keys.backward ? 1 : 0);
  const rInput = (keys.right ? 1 : 0) - (keys.left ? 1 : 0);
  let hx = horizForward[0] * fInput + right[0] * rInput;
  let hy = horizForward[1] * fInput + right[1] * rInput;
  let hz = horizForward[2] * fInput + right[2] * rInput;
  const hMag = Math.hypot(hx, hy, hz);

  let vx = state.horizVel ? state.horizVel[0] : 0;
  let vy = state.horizVel ? state.horizVel[1] : 0;
  let vz = state.horizVel ? state.horizVel[2] : 0;
  let recentMoveVel: Vec3 = state.recentMoveVel ? [...state.recentMoveVel] : [0, 0, 0];
  let recentMoveTimer = Math.max(0, (state.recentMoveTimer ?? 0) - clampedDt);

  if (hMag > 1e-9) {
    const mult = wantCrouch
      ? keys.sprint
        ? CROUCH_SPRINT_FACTOR
        : CROUCH_SPEED_FACTOR
      : keys.sprint
        ? SPRINT_FACTOR
        : keys.slow
          ? SLOW_FACTOR
          : 1.0;
    const targetSpeed = speed * mult;
    vx = (hx / hMag) * targetSpeed;
    vy = (hy / hMag) * targetSpeed;
    vz = (hz / hMag) * targetSpeed;
    recentMoveVel = [vx, vy, vz];
    recentMoveTimer = JUMP_MOMENTUM_MEMORY_S;
  } else if (jumped && recentMoveTimer > 0) {
    // Carry recent walking/running momentum across jump takeoff even if W dipped for a frame.
    vx = recentMoveVel[0];
    vy = recentMoveVel[1];
    vz = recentMoveVel[2];
  } else if (grounded) {
    vx = 0;
    vy = 0;
    vz = 0;
  } else if (clampedDt > 0) {
    // Very light air drag so a running jump sails smoothly forward across the full arc.
    const airKeep = Math.max(0, 1 - clampedDt * 0.15);
    vx *= airKeep;
    vy *= airKeep;
    vz *= airKeep;
  }

  const velMag = Math.hypot(vx, vy, vz);
  if (velMag > 1e-5 && clampedDt > 0) {
    let remX = vx * clampedDt;
    let remY = vy * clampedDt;
    let remZ = vz * clampedDt;

    const wallProbeHeights = wantCrouch
      ? [0.58, 1.05]
      : grounded
        ? [0.58, 1.05, 1.65]
        : [0.58, 1.05, 1.45];
    for (let pass = 0; pass < 2; pass++) {
      const remDist = Math.hypot(remX, remY, remZ);
      if (remDist < 1e-5) break;
      const dirX = remX / remDist;
      const dirY = remY / remDist;
      const dirZ = remZ / remDist;
      // Cast slightly further than the capsule radius so grazing-angle walls are still detected
      // before our perpendicular distance drops below `WALK_CAPSULE_RADIUS`.
      const probeDist = remDist + WALK_CAPSULE_RADIUS * 2.5;

      let closestWall: { hit: WalkRayHit; wn: Vec3; cosInto: number; perpDist: number; safeDist: number } | null = null;
      for (let hIdx = 0; hIdx < wallProbeHeights.length; hIdx++) {
        const h = wallProbeHeights[hIdx];
        const hit = raycast(
          [fx + up[0] * h, fy + up[1] * h, fz + up[2] * h],
          [dirX, dirY, dirZ],
          probeDist,
        );
        if (!hit) continue;
        // Steep surface (bulkhead / wall / equipment side): treat as solid blocker.
        if (Math.abs(dot(hit.normal, up)) < WALK_MIN_FLOOR_DOT) {
          const wn = horizontalDirection(hit.normal, up);
          if (!wn) continue;
          const cosInto = -(dirX * wn[0] + dirY * wn[1] + dirZ * wn[2]);
          if (cosInto <= 1e-4) continue;
          const perpDist = hit.distance * cosInto;
          const perpAfter = perpDist - remDist * cosInto;
          if (perpAfter >= WALK_CAPSULE_RADIUS) continue;
          const safeDist = Math.max(0, (perpDist - WALK_CAPSULE_RADIUS - 1e-3) / cosInto);
          if (!closestWall || safeDist < closestWall.safeDist) {
            closestWall = { hit, wn, cosInto, perpDist, safeDist };
          }
        }
      }

      if (!closestWall) {
        fx += remX;
        fy += remY;
        fz += remZ;
        break;
      }

      // Advance up to perpendicular capsule clearance in front of the wall, then slide along it.
      const { wn, safeDist } = closestWall;
      fx += dirX * safeDist;
      fy += dirY * safeDist;
      fz += dirZ * safeDist;

      // Remove inward component of carried horizontal velocity as well
      const vInto = vx * wn[0] + vy * wn[1] + vz * wn[2];
      if (vInto < 0) {
        vx -= wn[0] * vInto;
        vy -= wn[1] * vInto;
        vz -= wn[2] * vInto;
      }

      const leftDist = Math.max(0, remDist - safeDist);
      if (leftDist < 1e-5) break;

      const lx = dirX * leftDist;
      const ly = dirY * leftDist;
      const lz = dirZ * leftDist;
      const intoWall = lx * wn[0] + ly * wn[1] + lz * wn[2];
      if (intoWall < 0) {
        remX = lx - wn[0] * intoWall;
        remY = ly - wn[1] * intoWall;
        remZ = lz - wn[2] * intoWall;
      } else {
        break;
      }
    }
  }

  // 3) Gravity
  if (clampedDt > 0) {
    verticalVel = Math.max(-WALK_MAX_FALL_SPEED, verticalVel - WALK_GRAVITY * clampedDt);
  }
  const dyUp = verticalVel * clampedDt;

  // 4) Vertical travel: ceiling bump when rising, swept ground cast when standing/falling.
  if (dyUp > 0) {
    const headBase: Vec3 = [
      fx + up[0] * (eyeHeight - 0.1),
      fy + up[1] * (eyeHeight - 0.1),
      fz + up[2] * (eyeHeight - 0.1),
    ];
    const ceilHit = raycast(headBase, up, dyUp + 0.25);
    if (ceilHit) {
      const clear = Math.max(0, ceilHit.distance - 0.25);
      fx += up[0] * clear;
      fy += up[1] * clear;
      fz += up[2] * clear;
      verticalVel = 0;
    } else {
      fx += up[0] * dyUp;
      fy += up[1] * dyUp;
      fz += up[2] * dyUp;
    }
    grounded = false;
  } else {
    const downDir: Vec3 = [-up[0], -up[1], -up[2]];
    const castDist =
      wasGrounded && !jumped
        ? WALK_STEP_HEIGHT + WALK_STEP_DOWN
        : WALK_STEP_HEIGHT + -dyUp + 0.08;

    const probeGround = (ox: number, oy: number, oz: number): WalkRayHit | null => {
      const h = raycast(
        [ox + up[0] * WALK_STEP_HEIGHT, oy + up[1] * WALK_STEP_HEIGHT, oz + up[2] * WALK_STEP_HEIGHT],
        downDir,
        castDist,
      );
      return h && dot(h.normal, up) >= WALK_MIN_FLOOR_DOT ? h : null;
    };

    let groundHit = probeGround(fx, fy, fz);
    // If the center foot ray slips into a narrow seam between deck plates, probe a small foot circle.
    if (!groundHit) {
      const r = WALK_FOOT_SAMPLE_RADIUS;
      const offsets: readonly [number, number][] = [
        [r, 0],
        [-r, 0],
        [0, r],
        [0, -r],
      ];
      for (let i = 0; i < offsets.length; i++) {
        const [of, or] = offsets[i];
        const cand = probeGround(
          fx + horizForward[0] * of + right[0] * or,
          fy + horizForward[1] * of + right[1] * or,
          fz + horizForward[2] * of + right[2] * or,
        );
        if (cand && (!groundHit || cand.distance < groundHit.distance)) {
          groundHit = cand;
        }
      }
    }

    if (groundHit) {
      const elevDelta = WALK_STEP_HEIGHT - groundHit.distance;
      if ((wasGrounded && !jumped) || elevDelta >= dyUp - 0.05) {
        fx += up[0] * elevDelta;
        fy += up[1] * elevDelta;
        fz += up[2] * elevDelta;
        verticalVel = 0;
        grounded = true;
        coyoteTimer = WALK_COYOTE_TIME;
        lastSafeFeet = [fx, fy, fz];
      } else {
        fx += up[0] * dyUp;
        fy += up[1] * dyUp;
        fz += up[2] * dyUp;
        grounded = false;
      }
    } else {
      fx += up[0] * dyUp;
      fy += up[1] * dyUp;
      fz += up[2] * dyUp;
      grounded = false;
    }
  }

  const nextFeet: Vec3 = [fx, fy, fz];
  const eye: Vec3 = [
    fx + up[0] * eyeHeight,
    fy + up[1] * eyeHeight,
    fz + up[2] * eyeHeight,
  ];
  const target: Vec3 = [
    eye[0] + forward[0] * LOOK_DISTANCE,
    eye[1] + forward[1] * LOOK_DISTANCE,
    eye[2] + forward[2] * LOOK_DISTANCE,
  ];

  return {
    state: {
      feet: nextFeet,
      verticalVel,
      grounded,
      coyoteTimer,
      lastSafeFeet,
      horizVel: [vx, vy, vz],
      recentMoveVel,
      recentMoveTimer,
      eyeHeight,
      crouching: wantCrouch,
    },
    eye,
    target,
    jumped,
  };
}

/** Measure vertical headroom (metres) directly above `feet` up to `maxDist`, or null if open sky. */
export function measureHeadroom(
  feet: readonly [number, number, number],
  upVec: readonly [number, number, number],
  raycast: WalkRaycastFn,
  maxDist = 15,
): number | null {
  const up = normalize(upVec);
  const startOffset = 0.25;
  const hit = raycast(
    [feet[0] + up[0] * startOffset, feet[1] + up[1] * startOffset, feet[2] + up[2] * startOffset],
    up,
    Math.max(0.1, maxDist - startOffset),
  );
  return hit ? hit.distance + startOffset : null;
}

/**
 * Pick a standing spawn pose when the user clicks the Walk button directly (without dragging Pegman):
 * 1) If already hovering just above a walkable deck (< 3.5 m below the camera), drop straight onto it.
 * 2) Else cast along the camera center view ray — if it hits a walkable deck, land there.
 * 3) Else cast straight down from the camera.
 * 4) Else cast straight down from above the model's bounding-box center (plus small offsets in case
 *    there is a central hatch) so the user lands right on top of the structure.
 * Returns `null` if no walkable surface is found (e.g. an empty scene), so the caller can fall back to Fly.
 */
export function pickWalkSpawnPose(
  cameraEye: readonly [number, number, number],
  cameraTarget: readonly [number, number, number],
  upVec: readonly [number, number, number],
  modelBounds: readonly [number, number, number, number, number, number] | null,
  raycast: WalkRaycastFn,
): { eye: Vec3; target: Vec3 } | null {
  const up = normalize(upVec);
  const downDir: Vec3 = [-up[0], -up[1], -up[2]];

  // 1) Close deck directly below the current camera
  const closeBelow = raycast([cameraEye[0], cameraEye[1], cameraEye[2]], downDir, 3.5);
  if (closeBelow && dot(closeBelow.normal, up) >= WALK_MIN_FLOOR_DOT) {
    return pegmanDropPose(closeBelow.point, cameraEye, cameraTarget, up, modelBounds, WALK_EYE_HEIGHT);
  }

  // 2) Center-screen view ray onto a walkable deck
  const viewDir: Vec3 = [
    cameraTarget[0] - cameraEye[0],
    cameraTarget[1] - cameraEye[1],
    cameraTarget[2] - cameraEye[2],
  ];
  const viewLen = Math.hypot(viewDir[0], viewDir[1], viewDir[2]);
  if (viewLen > 1e-6) {
    const viewHit = raycast(
      [cameraEye[0], cameraEye[1], cameraEye[2]],
      [viewDir[0] / viewLen, viewDir[1] / viewLen, viewDir[2] / viewLen],
      1e5,
    );
    if (viewHit && dot(viewHit.normal, up) >= WALK_MIN_FLOOR_DOT) {
      return pegmanDropPose(viewHit.point, cameraEye, cameraTarget, up, modelBounds, WALK_EYE_HEIGHT);
    }
  }

  // 3) Directly below the camera at any distance
  const below = raycast([cameraEye[0], cameraEye[1], cameraEye[2]], downDir, 1e5);
  if (below && dot(below.normal, up) >= WALK_MIN_FLOOR_DOT) {
    return pegmanDropPose(below.point, cameraEye, cameraTarget, up, modelBounds, WALK_EYE_HEIGHT);
  }

  // 4) Drop from above the model bounding-box center onto the top deck
  if (modelBounds) {
    const cx = 0.5 * (modelBounds[0] + modelBounds[3]);
    const cy = 0.5 * (modelBounds[1] + modelBounds[4]);
    const cz = 0.5 * (modelBounds[2] + modelBounds[5]);
    const sx = modelBounds[3] - modelBounds[0];
    const sy = modelBounds[4] - modelBounds[1];
    const sz = modelBounds[5] - modelBounds[2];
    const span = Math.hypot(sx, sy, sz);
    const startHeight = span * 0.6 + 10;
    const castLen = span * 1.5 + 25;
    const { refForward, refRight } = referenceAxes(up);
    const step = Math.min(3.0, Math.max(0.5, span * 0.08));
    const offsets: readonly [number, number][] = [
      [0, 0],
      [step, 0],
      [-step, 0],
      [0, step],
      [0, -step],
    ];
    for (let i = 0; i < offsets.length; i++) {
      const [of, or] = offsets[i];
      const ox = cx + up[0] * startHeight + refForward[0] * of + refRight[0] * or;
      const oy = cy + up[1] * startHeight + refForward[1] * of + refRight[1] * or;
      const oz = cz + up[2] * startHeight + refForward[2] * of + refRight[2] * or;
      const topHit = raycast([ox, oy, oz], downDir, castLen);
      if (topHit && dot(topHit.normal, up) >= WALK_MIN_FLOOR_DOT) {
        return pegmanDropPose(topHit.point, cameraEye, cameraTarget, up, modelBounds, WALK_EYE_HEIGHT);
      }
    }
  }

  return null;
}

/** True when `feet` has fallen more than `margin` metres below the lowest point of `bounds` along `up`. */
export function isFellBelowBounds(
  feet: readonly [number, number, number],
  upVec: readonly [number, number, number],
  bounds: readonly [number, number, number, number, number, number] | null,
  margin = 20,
): boolean {
  if (!bounds) return false;
  const up = normalize(upVec);
  // Project all 8 corners (equivalently, min along up using component signs).
  const minX = up[0] >= 0 ? bounds[0] : bounds[3];
  const minY = up[1] >= 0 ? bounds[1] : bounds[4];
  const minZ = up[2] >= 0 ? bounds[2] : bounds[5];
  const minElev = minX * up[0] + minY * up[1] + minZ * up[2];
  const curElev = feet[0] * up[0] + feet[1] * up[1] + feet[2] * up[2];
  return curElev < minElev - margin;
}
