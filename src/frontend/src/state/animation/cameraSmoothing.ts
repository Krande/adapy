// Turning a recorded camera stream into a few smooth keys: what a take recorded from the view (a 3D
// mouse, the keyboard, a drag) becomes before it is kept.
//
// 1. Smoothing (`smoothSamples`): each sample is replaced by a local quadratic fit of its
//    neighbours in time, weighted by a Gaussian of width `sigma` seconds. Centred, so it has no lag:
//    the smoothed path follows the motion where it was, only without the device's jitter. The view
//    direction is smoothed as a unit vector and the distance to the target on its own, so a turn
//    stays a turn (the look-at is not averaged through a shortened target).
// 2. Keys (`fitKeysToSpline`): the fewest keys, interpolated as playback interpolates them (the
//    monotone spline, `smooth`), whose path stays within `tolerance` of the smoothed samples at every
//    sample: seeded by the straight-line thinning, then a key is added where the spline is furthest
//    off until none is further than the tolerance.
//
// Pure functions over plain numbers (__tests__/state/cameraSmoothing.test.ts).

import {
    copyShot,
    sampleCameraKeys,
    shotDistance,
    simplifySamples,
    type CameraKeyframe,
    type CameraSample,
    type CameraShot,
    type Vec3,
} from "./cameraKeyframes";

/** Values of a sample the smoothing fits one by one: position (3), view direction (3), distance, fov. */
const CHANNELS = 8;

function decompose(s: CameraShot, out: Float64Array, at: number): void {
    const dx = s.target[0] - s.position[0], dy = s.target[1] - s.position[1], dz = s.target[2] - s.position[2];
    const r = Math.hypot(dx, dy, dz) || 1e-9;
    out[at] = s.position[0];
    out[at + 1] = s.position[1];
    out[at + 2] = s.position[2];
    out[at + 3] = dx / r;
    out[at + 4] = dy / r;
    out[at + 5] = dz / r;
    out[at + 6] = r;
    out[at + 7] = s.fovDeg;
}

function compose(v: ArrayLike<number>, at: number): CameraShot {
    let dx = v[at + 3], dy = v[at + 4], dz = v[at + 5];
    const n = Math.hypot(dx, dy, dz) || 1;
    dx /= n;
    dy /= n;
    dz /= n;
    const r = Math.max(1e-6, v[at + 6]);
    const p: Vec3 = [v[at], v[at + 1], v[at + 2]];
    return {position: p, target: [p[0] + dx * r, p[1] + dy * r, p[2] + dz * r], fovDeg: v[at + 7]};
}

/** `samples` smoothed by a local quadratic fit with a Gaussian of `sigma` seconds (0: as they are). */
export function smoothSamples(samples: readonly CameraSample[], sigma: number): CameraSample[] {
    const n = samples.length;
    if (!(sigma > 0) || n < 3) return samples.map((s) => ({t: s.t, shot: copyShot(s.shot)}));
    const raw = new Float64Array(n * CHANNELS);
    samples.forEach((s, i) => decompose(s.shot, raw, i * CHANNELS));
    const out: CameraSample[] = [];
    const reach = 3 * sigma;
    let lo = 0;
    const fitted = new Float64Array(CHANNELS);
    for (let i = 0; i < n; i++) {
        const ti = samples[i].t;
        while (samples[lo].t < ti - reach) lo++;
        // Weighted moments of (t - ti) for a quadratic fit, and of each channel against them.
        let s0 = 0, s1 = 0, s2 = 0, s3 = 0, s4 = 0;
        const m0 = new Float64Array(CHANNELS), m1 = new Float64Array(CHANNELS), m2 = new Float64Array(CHANNELS);
        for (let j = lo; j < n && samples[j].t <= ti + reach; j++) {
            const x = samples[j].t - ti;
            const w = Math.exp(-0.5 * (x / sigma) ** 2);
            const x2 = x * x;
            s0 += w;
            s1 += w * x;
            s2 += w * x2;
            s3 += w * x2 * x;
            s4 += w * x2 * x2;
            for (let c = 0; c < CHANNELS; c++) {
                const y = raw[j * CHANNELS + c];
                m0[c] += w * y;
                m1[c] += w * x * y;
                m2[c] += w * x2 * y;
            }
        }
        // Solve [s0 s1 s2; s1 s2 s3; s2 s3 s4] [a b c] = [m0 m1 m2] for a, the value at ti.
        const det = s0 * (s2 * s4 - s3 * s3) - s1 * (s1 * s4 - s3 * s2) + s2 * (s1 * s3 - s2 * s2);
        const scale = Math.max(1e-300, Math.abs(s0 * s2 * s4));
        for (let c = 0; c < CHANNELS; c++) {
            if (Math.abs(det) > 1e-12 * scale) {
                fitted[c] = (m0[c] * (s2 * s4 - s3 * s3) - s1 * (m1[c] * s4 - s3 * m2[c]) + s2 * (m1[c] * s3 - s2 * m2[c])) / det;
            } else {
                // Too few neighbours for a curve: their weighted mean.
                fitted[c] = m0[c] / s0;
            }
        }
        out.push({t: ti, shot: compose(fitted, 0)});
    }
    return out;
}

/** The fewest `smooth` keys whose playback path stays within `tolerance` (scene units, as
 *  `shotDistance` measures) of `samples` at each sample's time. `makeId` names each key. */
export function fitKeysToSpline(samples: readonly CameraSample[], tolerance: number, makeId: () => string): CameraKeyframe[] {
    const n = samples.length;
    const keyOf = (i: number): CameraKeyframe => ({id: makeId(), t: samples[i].t, shot: copyShot(samples[i].shot), interp: "smooth"});
    if (n <= 2) return samples.map((_, i) => keyOf(i));
    const tol = Math.max(1e-9, tolerance);
    const chosen = new Set(simplifySamples(samples, tol));
    const at: CameraShot = {position: [0, 0, 0], target: [0, 0, 0], fovDeg: 50};
    for (;;) {
        const idx = [...chosen].sort((a, b) => a - b);
        const keys = idx.map((i) => ({id: String(i), t: samples[i].t, shot: samples[i].shot, interp: "smooth" as const}));
        let worst = -1;
        let worstAt = -1;
        for (let i = 0; i < n; i++) {
            if (chosen.has(i)) continue;
            sampleCameraKeys(keys, samples[i].t, at);
            const d = shotDistance(samples[i].shot, at);
            if (d > worst) {
                worst = d;
                worstAt = i;
            }
        }
        if (worstAt < 0 || worst <= tol) return idx.map(keyOf);
        chosen.add(worstAt);
    }
}

/** How far a key path strays from `samples` at their times: the largest `shotDistance`. */
export function maxDeviation(keys: readonly CameraKeyframe[], samples: readonly CameraSample[]): number {
    const at: CameraShot = {position: [0, 0, 0], target: [0, 0, 0], fovDeg: 50};
    let worst = 0;
    for (const s of samples) {
        sampleCameraKeys(keys, s.t, at);
        worst = Math.max(worst, shotDistance(s.shot, at));
    }
    return worst;
}

/** The RMS jerk (third derivative of the position, units / s³) of a path sampled every `dt` seconds
 *  by `positionAt`, from `t0` to `t1`: how un-smooth a camera's motion is. */
export function rmsJerk(positionAt: (t: number) => readonly number[], t0: number, t1: number, dt: number): number {
    const p: (readonly number[])[] = [];
    for (let t = t0; t <= t1 + 1e-9; t += dt) p.push(positionAt(t));
    if (p.length < 4) return 0;
    let sum = 0;
    for (let i = 0; i + 3 < p.length; i++) {
        let sq = 0;
        for (let k = 0; k < 3; k++) {
            const j = (p[i + 3][k] - 3 * p[i + 2][k] + 3 * p[i + 1][k] - p[i][k]) / (dt * dt * dt);
            sq += j * j;
        }
        sum += sq;
    }
    return Math.sqrt(sum / (p.length - 3));
}

/** A recording made into keys: smoothed with `sigma` seconds, then fitted within `tolerance`. */
export function recordingToKeys(samples: readonly CameraSample[], sigma: number, tolerance: number, makeId: () => string): CameraKeyframe[] {
    const sorted = [...samples].sort((a, b) => a.t - b.t);
    // Repeats of one moment (two frames with one clock time) are one sample.
    const unique = sorted.filter((s, i) => i === 0 || s.t - sorted[i - 1].t > 1e-6);
    return fitKeysToSpline(smoothSamples(unique, sigma), tolerance, makeId);
}
