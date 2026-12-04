// A recorded camera stream made into keys: a 6-DOF path flown with a 3D mouse's jitter (seeded
// noise on a known smooth path) comes out as a few smooth keys whose playback follows the true path
// closely, with far less jerk than keys taken from the raw stream. Also the smoothing's own promises:
// no lag on a steady motion, a turn kept a turn, and the fit staying within its tolerance.
import assert from "node:assert/strict";
import {test} from "node:test";

import {mergeRecording, sampleCameraKeys, type CameraSample, type CameraShot} from "@/state/animation/cameraKeyframes";
import {fitKeysToSpline, maxDeviation, recordingToKeys, rmsJerk, smoothSamples} from "@/state/animation/cameraSmoothing";

/** A seeded PRNG (mulberry32) and normal deviates from it (Box-Muller). */
function rng(seed: number) {
    let a = seed >>> 0;
    const uniform = () => {
        a = (a + 0x6d2b79f5) >>> 0;
        let t = a;
        t = Math.imul(t ^ (t >>> 15), t | 1);
        t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
    return () => Math.sqrt(-2 * Math.log(1 - uniform())) * Math.cos(2 * Math.PI * uniform());
}

/** The true path: an orbit that climbs and dips, looking at a target that wanders, a lens that zooms. */
const truth = (t: number): CameraShot => ({
    position: [10 * Math.cos(0.5 * t), 10 * Math.sin(0.5 * t), 3 + Math.sin(0.3 * t)],
    target: [Math.sin(0.2 * t), Math.cos(0.2 * t), 1],
    fovDeg: 50 + 5 * Math.sin(0.4 * t),
});

/** What a recording of it at 60 Hz looks like with a 3D mouse's jitter: 3 cm on the eye and the
 *  target, 0.3 degrees on the field of view. */
function noisyRecording(seconds = 10, hz = 60, noise = 0.03, seed = 7): CameraSample[] {
    const n = rng(seed);
    const out: CameraSample[] = [];
    for (let i = 0; i <= seconds * hz; i++) {
        const t = i / hz;
        const s = truth(t);
        out.push({
            t,
            shot: {
                position: [s.position[0] + noise * n(), s.position[1] + noise * n(), s.position[2] + noise * n()],
                target: [s.target[0] + noise * n(), s.target[1] + noise * n(), s.target[2] + noise * n()],
                fovDeg: s.fovDeg + 10 * noise * n(),
            },
        });
    }
    return out;
}

const truthSamples = (seconds = 10, hz = 120): CameraSample[] =>
    Array.from({length: seconds * hz + 1}, (_, i) => ({t: i / hz, shot: truth(i / hz)}));

let id = 0;
const makeId = () => `k${++id}`;
const playbackJerk = (keys: ReturnType<typeof recordingToKeys>) =>
    rmsJerk((t) => sampleCameraKeys(keys, t)!.position, 0.5, 9.5, 1 / 60);

test("a noisy 3D-mouse recording becomes few smooth keys that follow the true path (seeded)", () => {
    const raw = noisyRecording();
    const tolerance = 0.02;
    // Before: the straight-line thinning of the raw stream, as a recording was kept until now.
    const before = mergeRecording([], raw, tolerance, makeId);
    // After: smoothed (0.2 s, the default), then fitted to the playback spline within the tolerance.
    const after = recordingToKeys(raw, 0.2, tolerance, makeId);
    const truthAt = truthSamples();
    const report = {
        samples: raw.length,
        keysBefore: before.length,
        keysAfter: after.length,
        maxDevFromTruthBefore: maxDeviation(before, truthAt),
        maxDevFromTruthAfter: maxDeviation(after, truthAt),
        jerkTruth: rmsJerk((t) => truth(t).position, 0.5, 9.5, 1 / 60),
        jerkBefore: playbackJerk(before),
        jerkAfter: playbackJerk(after),
    };
    console.log("[smoothing]", JSON.stringify(report, (_, v) => (typeof v === "number" ? Number(v.toPrecision(4)) : v)));
    assert.ok(report.keysAfter < report.keysBefore / 4, "far fewer keys than from the raw stream");
    assert.ok(report.keysAfter < raw.length / 8, "about a key every 0.15 s");
    assert.ok(report.maxDevFromTruthAfter < 0.03, `within 3 cm of the true path everywhere (${report.maxDevFromTruthAfter})`);
    assert.ok(report.maxDevFromTruthAfter < report.maxDevFromTruthBefore, "closer to the true path than the raw keys");
    assert.ok(report.jerkAfter < report.jerkBefore / 1000, "three orders of magnitude less jerk");
    // The rest is the cubic pieces' own: the spline is C1, its acceleration steps at a key.
    assert.ok(report.jerkAfter < 40, `jerk ${report.jerkAfter}`);
});

test("the fitted keys' playback stays within the tolerance of the smoothed motion at every sample", () => {
    const smoothed = smoothSamples(noisyRecording(6, 60, 0.03, 11), 0.12);
    for (const tolerance of [0.05, 0.01, 0.002]) {
        const keys = fitKeysToSpline(smoothed, tolerance, makeId);
        assert.ok(maxDeviation(keys, smoothed) <= tolerance + 1e-9, `tolerance ${tolerance}`);
        assert.ok(keys.every((k) => k.interp === "smooth"), "keyed as playback interpolates them");
    }
});

test("smoothing has no lag on a steady motion and keeps a turn a turn", () => {
    // A straight move at constant speed is a quadratic's exact case: unchanged, no lag.
    const line: CameraSample[] = Array.from({length: 121}, (_, i) => {
        const t = i / 60;
        return {t, shot: {position: [t * 2, 0, 1], target: [t * 2, 5, 1], fovDeg: 40}};
    });
    const out = smoothSamples(line, 0.2);
    for (let i = 0; i < line.length; i++) {
        assert.ok(Math.abs(out[i].shot.position[0] - line[i].shot.position[0]) < 1e-9, `no lag at ${i}`);
        assert.ok(Math.abs(out[i].shot.target[1] - 5) < 1e-9);
    }
    // Panning on the spot (only the view direction turns): the target stays at its distance.
    const pan: CameraSample[] = Array.from({length: 121}, (_, i) => {
        const a = (i / 120) * Math.PI;
        return {t: i / 60, shot: {position: [0, 0, 0], target: [4 * Math.cos(a), 4 * Math.sin(a), 0], fovDeg: 40}};
    });
    for (const s of smoothSamples(pan, 0.2)) {
        assert.ok(Math.abs(Math.hypot(...s.shot.target) - 4) < 1e-6, "the look-at distance is kept while turning");
    }
    // Off: the samples as they are.
    assert.deepEqual(smoothSamples(line, 0)[60], line[60]);
});

test("the playback spline does not overshoot a key", () => {
    const keys = fitKeysToSpline(
        [0, 1, 2, 3].map((t) => ({t, shot: {position: [t < 2 ? 0 : 1, 0, 0], target: [0, 1, 0], fovDeg: 50}})),
        0,
        makeId,
    );
    for (let t = 0; t <= 3; t += 0.01) {
        const x = sampleCameraKeys(keys, t)!.position[0];
        assert.ok(x >= -1e-12 && x <= 1 + 1e-12, `${x} at ${t}: no swing past the keys`);
    }
});
