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
}

export const MAX_PITCH = (89 * Math.PI) / 180;
export const LOOK_DISTANCE = 1.0;
export const SPRINT_FACTOR = 3.0;
export const SLOW_FACTOR = 0.25;
/** Default standing eye height above a dropped-on surface (metres). */
export const WALK_EYE_HEIGHT = 1.7;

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
  if (!bounds) return 3.0;
  const diag = Math.hypot(bounds[3] - bounds[0], bounds[4] - bounds[1], bounds[5] - bounds[2]);
  if (!Number.isFinite(diag) || diag <= 0) return 3.0;
  return clampWalkSpeed(Math.min(12.0, Math.max(1.5, Math.round(diag * 0.08 * 10) / 10)));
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
): { eye: Vec3; target: Vec3 } {
  const up = normalize(upVec);
  const eye: Vec3 = [
    hitWorld[0] + up[0] * eyeHeight,
    hitWorld[1] + up[1] * eyeHeight,
    hitWorld[2] + up[2] * eyeHeight,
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
