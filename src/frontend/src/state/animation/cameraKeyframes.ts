// The arithmetic of a camera that moves over time: its keyframes (a shot -- where it stands, what
// it looks at, its field of view -- at a moment on the playback clock), how the shot between two
// keys is worked out, the edits a timeline makes to the keys (insert or update at a time, delete,
// retime, paste), the thinning of a recorded run of samples into keys, and the JSON a camera path
// is saved as. Pure functions over plain numbers: no DOM, no three.js, no store, so each is tested
// on its own (__tests__/state/cameraKeyframes.test.ts) and both viewports share them.
//
// Coordinates are the scene's own (the loaded model's file, z-up), as `ctx.scene.placeCamera` takes
// them: a viewport's world is that plus the scene frame's offset (state/sceneFrameStore).

export type Vec3 = [number, number, number];

/** What a camera sees: where it stands, what it looks at, and its vertical field of view. */
export interface CameraShot {
    position: Vec3;
    target: Vec3;
    fovDeg: number;
}

/** How a key goes on to the next one:
 *  - `constant`: holds its shot until the next key (a cut);
 *  - `linear`: straight on at an even speed;
 *  - `ease`: straight on, starting and stopping gently (ease in and out);
 *  - `smooth`: a curve through the neighbouring keys (a monotone cubic Hermite spline whose tangents
 *    follow the keys before and after, in time), so a path of several keys has no corners and no
 *    overshoot past a key. */
export type KeyInterpolation = "constant" | "linear" | "ease" | "smooth";

export const KEY_INTERPOLATIONS: readonly KeyInterpolation[] = ["constant", "linear", "ease", "smooth"];

export const INTERPOLATION_LABELS: Record<KeyInterpolation, string> = {
    constant: "Constant (cut)",
    linear: "Linear",
    ease: "Ease in/out",
    smooth: "Smooth (spline)",
};

export interface CameraKeyframe {
    /** Unique within its camera. */
    id: string;
    /** Seconds on the playback clock. */
    t: number;
    shot: CameraShot;
    /** How it goes on to the next key. */
    interp: KeyInterpolation;
}

/** Two keys closer than this in time are at the same moment: an insert there updates the key. */
export const KEY_TIME_EPSILON = 1e-4;

export const MIN_FOV_DEG = 1;
export const MAX_FOV_DEG = 170;

export const clampFov = (deg: number): number => (Number.isFinite(deg) ? Math.max(MIN_FOV_DEG, Math.min(MAX_FOV_DEG, deg)) : 50);

export const copyShot = (s: CameraShot): CameraShot => ({position: [...s.position] as Vec3, target: [...s.target] as Vec3, fovDeg: s.fovDeg});

export function sameShot(a: CameraShot, b: CameraShot, eps = 1e-9): boolean {
    for (let k = 0; k < 3; k++) {
        if (Math.abs(a.position[k] - b.position[k]) > eps || Math.abs(a.target[k] - b.target[k]) > eps) return false;
    }
    return Math.abs(a.fovDeg - b.fovDeg) <= eps;
}

/** Keys in time order (a stable sort: keys at the same time keep their order). */
export const sortKeys = (keys: readonly CameraKeyframe[]): CameraKeyframe[] => [...keys].sort((a, b) => a.t - b.t);

// ── Sampling ────────────────────────────────────────────────────────────────

/** The eased fraction of `ease`: smoothstep, 0 and 1 with no speed at either end. */
export const easeInOut = (u: number): number => u * u * (3 - 2 * u);

/** The index of the last key at or before `t` in time-ordered `keys`; -1 before the first. */
export function keyIndexAt(keys: readonly CameraKeyframe[], t: number): number {
    let lo = 0;
    let hi = keys.length;
    while (lo < hi) {
        const mid = (lo + hi) >>> 1;
        if (keys[mid].t <= t) lo = mid + 1;
        else hi = mid;
    }
    return lo - 1;
}

function hermite(p1: number, p2: number, m1: number, m2: number, dt: number, u: number): number {
    const u2 = u * u, u3 = u2 * u;
    return (2 * u3 - 3 * u2 + 1) * p1 + (u3 - 2 * u2 + u) * dt * m1 + (-2 * u3 + 3 * u2) * p2 + (u3 - u2) * dt * m2;
}

/** The slope (per second) of one number of the keys at key `i`: the finite difference over its
 *  neighbours in time, one-sided at the ends. */
function slope(keys: readonly CameraKeyframe[], i: number, read: (s: CameraShot) => number): number {
    const secant = (a: number, b: number): number => {
        const dt = keys[b].t - keys[a].t;
        return dt > 0 ? (read(keys[b].shot) - read(keys[a].shot)) / dt : 0;
    };
    const last = keys.length - 1;
    if (i <= 0) return last > 0 ? secant(0, 1) : 0;
    if (i >= last) return secant(last - 1, last);
    // Monotone between keys (Fritsch-Butland): a key that is a turning point has no slope, and
    // elsewhere the slope is the weighted harmonic mean of the two secants, so the curve never
    // overshoots a key -- a camera path does not swing past where it was keyed.
    const d0 = secant(i - 1, i), d1 = secant(i, i + 1);
    if (d0 * d1 <= 0) return 0;
    const h0 = keys[i].t - keys[i - 1].t, h1 = keys[i + 1].t - keys[i].t;
    return (3 * (h0 + h1)) / ((2 * h1 + h0) / d0 + (h1 + 2 * h0) / d1);
}

const READERS: ((s: CameraShot) => number)[] = [
    (s) => s.position[0], (s) => s.position[1], (s) => s.position[2],
    (s) => s.target[0], (s) => s.target[1], (s) => s.target[2],
    (s) => s.fovDeg,
];

function write(out: CameraShot, k: number, v: number): void {
    if (k < 3) out.position[k] = v;
    else if (k < 6) out.target[k - 3] = v;
    else out.fovDeg = v;
}

/** The shot of time-ordered `keys` at `t`, into `out` (made when left out); null without keys.
 *  Before the first key it is the first's, after the last the last's. */
export function sampleCameraKeys(keys: readonly CameraKeyframe[], t: number, out?: CameraShot): CameraShot | null {
    if (!keys.length) return null;
    const shot = out ?? {position: [0, 0, 0], target: [0, 0, 0], fovDeg: 50};
    const i = keyIndexAt(keys, t);
    const set = (s: CameraShot) => {
        for (let k = 0; k < 7; k++) write(shot, k, READERS[k](s));
        return shot;
    };
    if (i < 0) return set(keys[0].shot);
    if (i >= keys.length - 1) return set(keys[keys.length - 1].shot);
    const a = keys[i], b = keys[i + 1];
    const dt = b.t - a.t;
    if (a.interp === "constant" || !(dt > 0)) return set(a.shot);
    let u = Math.max(0, Math.min(1, (t - a.t) / dt));
    if (a.interp === "smooth") {
        for (let k = 0; k < 7; k++) {
            const read = READERS[k];
            write(shot, k, hermite(read(a.shot), read(b.shot), slope(keys, i, read), slope(keys, i + 1, read), dt, u));
        }
        shot.fovDeg = clampFov(shot.fovDeg);
        return shot;
    }
    if (a.interp === "ease") u = easeInOut(u);
    for (let k = 0; k < 7; k++) {
        const read = READERS[k];
        write(shot, k, read(a.shot) + (read(b.shot) - read(a.shot)) * u);
    }
    return shot;
}

/** The camera's path for drawing: `count` positions evenly spaced in time over its keys, as
 *  line segments (six numbers each); empty with fewer than two keys. */
export function pathSegments(keys: readonly CameraKeyframe[], count = 96): Float32Array {
    if (keys.length < 2) return new Float32Array(0);
    const t0 = keys[0].t, t1 = keys[keys.length - 1].t;
    const n = Math.max(2, Math.round(count));
    const out = new Float32Array((n - 1) * 6);
    const s: CameraShot = {position: [0, 0, 0], target: [0, 0, 0], fovDeg: 50};
    let prev: Vec3 | null = null;
    for (let i = 0; i < n; i++) {
        sampleCameraKeys(keys, t0 + ((t1 - t0) * i) / (n - 1), s);
        const p: Vec3 = [...s.position] as Vec3;
        if (prev) out.set([...prev, ...p], (i - 1) * 6);
        prev = p;
    }
    return out;
}

// ── Edits ───────────────────────────────────────────────────────────────────

/** The key at `t` (within `eps`), or null. */
export function keyAt(keys: readonly CameraKeyframe[], t: number, eps = KEY_TIME_EPSILON): CameraKeyframe | null {
    let best: CameraKeyframe | null = null;
    for (const k of keys) if (Math.abs(k.t - t) <= eps && (!best || Math.abs(k.t - t) < Math.abs(best.t - t))) best = k;
    return best;
}

/** Keys with `shot` at `t`: the key already there takes it (keeping its id and interpolation),
 *  else a new one (`id`, `interp`) is put in its place in time. */
export function upsertKey(
    keys: readonly CameraKeyframe[],
    t: number,
    shot: CameraShot,
    newKey: {id: string; interp: KeyInterpolation},
    eps = KEY_TIME_EPSILON,
): CameraKeyframe[] {
    const at = keyAt(keys, t, eps);
    if (at) return keys.map((k) => (k === at ? {...k, shot: copyShot(shot)} : k));
    return sortKeys([...keys, {id: newKey.id, t: Math.max(0, t), shot: copyShot(shot), interp: newKey.interp}]);
}

export function removeKeys(keys: readonly CameraKeyframe[], ids: Iterable<string>): CameraKeyframe[] {
    const drop = new Set(ids);
    return keys.filter((k) => !drop.has(k.id));
}

/** Keys with some of them at new times (`moves`: id to seconds, kept at 0 or later). A moved key
 *  that lands on a key that stayed (within `eps`) replaces it: one key per moment. */
export function retimeKeys(keys: readonly CameraKeyframe[], moves: ReadonlyMap<string, number>, eps = KEY_TIME_EPSILON): CameraKeyframe[] {
    const moved = keys.filter((k) => moves.has(k.id)).map((k) => ({...k, t: Math.max(0, moves.get(k.id) ?? k.t)}));
    const stayed = keys.filter((k) => !moves.has(k.id) && !moved.some((m) => Math.abs(m.t - k.t) <= eps));
    return sortKeys([...stayed, ...moved]);
}

export function setInterpolation(keys: readonly CameraKeyframe[], ids: Iterable<string>, interp: KeyInterpolation): CameraKeyframe[] {
    const set = new Set(ids);
    return keys.map((k) => (set.has(k.id) && k.interp !== interp ? {...k, interp} : k));
}

/** The time of the next key after (`direction` 1) or the last before (-1) `t`; null for none. */
export function nextKeyTime(keys: readonly CameraKeyframe[], t: number, direction: 1 | -1, eps = KEY_TIME_EPSILON): number | null {
    if (direction > 0) {
        for (const k of keys) if (k.t > t + eps) return k.t;
        return null;
    }
    for (let i = keys.length - 1; i >= 0; i--) if (keys[i].t < t - eps) return keys[i].t;
    return null;
}

/** The time the keys end at; 0 without keys. */
export const keysEnd = (keys: readonly CameraKeyframe[]): number => (keys.length ? keys[keys.length - 1].t : 0);

// ── Recording ───────────────────────────────────────────────────────────────

/** A shot the viewport had at a moment of a recording. */
export interface CameraSample {
    t: number;
    shot: CameraShot;
}

/** How far a shot is from another, as one number: the larger of the distances its position and its
 *  target moved, and of how far its field of view changed (in degrees, scaled by `fovWeight`). */
export function shotDistance(a: CameraShot, b: CameraShot, fovWeight = 0.05): number {
    const d = (p: readonly number[], q: readonly number[]) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
    return Math.max(d(a.position, b.position), d(a.target, b.target), Math.abs(a.fovDeg - b.fovDeg) * fovWeight);
}

/** The few samples of a recording a straight run through them stays within `tolerance` of (scene
 *  units): the first and the last always, and between them the one furthest from the straight run
 *  wherever that is further than the tolerance (Ramer-Douglas-Peucker over time). A tolerance of 0
 *  keeps every sample but those a straight run passes through anyway. Returns indices into `samples`, ascending. */
export function simplifySamples(samples: readonly CameraSample[], tolerance: number): number[] {
    const n = samples.length;
    if (n <= 2) return samples.map((_, i) => i);
    const keep = new Uint8Array(n);
    keep[0] = 1;
    keep[n - 1] = 1;
    // Rounding is no deviation: a tolerance of 0 still drops samples on a straight run.
    const tol = Math.max(1e-9, Number.isFinite(tolerance) ? tolerance : 0);
    const between: CameraShot = {position: [0, 0, 0], target: [0, 0, 0], fovDeg: 50};
    const stack: [number, number][] = [[0, n - 1]];
    while (stack.length) {
        const [lo, hi] = stack.pop()!;
        if (hi - lo < 2) continue;
        const a = samples[lo], b = samples[hi];
        const span = b.t - a.t;
        let worst = -1;
        let at = -1;
        for (let i = lo + 1; i < hi; i++) {
            const u = span > 0 ? (samples[i].t - a.t) / span : 0;
            for (let k = 0; k < 7; k++) write(between, k, READERS[k](a.shot) + (READERS[k](b.shot) - READERS[k](a.shot)) * u);
            const d = shotDistance(samples[i].shot, between);
            if (d > worst) {
                worst = d;
                at = i;
            }
        }
        if (at >= 0 && worst > tol) {
            keep[at] = 1;
            stack.push([lo, at], [at, hi]);
        }
    }
    const out: number[] = [];
    for (let i = 0; i < n; i++) if (keep[i]) out.push(i);
    return out;
}

/** The keys after a recording from `samples[0].t` to the last sample's time: the keys outside that
 *  span stay, the ones inside it are replaced by the samples `simplifySamples` keeps (linear, as
 *  recorded). `makeId` names each new key. */
export function mergeRecording(
    keys: readonly CameraKeyframe[],
    samples: readonly CameraSample[],
    tolerance: number,
    makeId: () => string,
    /** What the samples become: left out, the straight-line thinning as linear keys. */
    toKeys?: (sorted: readonly CameraSample[]) => CameraKeyframe[],
): CameraKeyframe[] {
    if (!samples.length) return [...keys];
    const sorted = [...samples].sort((a, b) => a.t - b.t);
    const t0 = sorted[0].t, t1 = sorted[sorted.length - 1].t;
    const outside = keys.filter((k) => k.t < t0 - KEY_TIME_EPSILON || k.t > t1 + KEY_TIME_EPSILON);
    if (toKeys) return sortKeys([...outside, ...toKeys(sorted)]);
    const kept = simplifySamples(sorted, tolerance).map((i) => sorted[i]);
    return sortKeys([...outside, ...kept.map((s) => ({id: makeId(), t: s.t, shot: copyShot(s.shot), interp: "linear" as const}))]);
}

// ── Copy and paste ──────────────────────────────────────────────────────────

/** Keys as the clipboard keeps them: times from the first of them, so a paste puts them at a moment. */
export interface CopiedKeys {
    keys: {dt: number; shot: CameraShot; interp: KeyInterpolation}[];
}

export function copyKeys(keys: readonly CameraKeyframe[], ids: Iterable<string>): CopiedKeys | null {
    const set = new Set(ids);
    const chosen = keys.filter((k) => set.has(k.id));
    if (!chosen.length) return null;
    const t0 = chosen[0].t;
    return {keys: chosen.map((k) => ({dt: k.t - t0, shot: copyShot(k.shot), interp: k.interp}))};
}

/** `keys` with the copied ones pasted from `at` on (each replacing a key at its moment). */
export function pasteKeys(keys: readonly CameraKeyframe[], copied: CopiedKeys, at: number, makeId: () => string): CameraKeyframe[] {
    let out = [...keys];
    for (const c of copied.keys) {
        const t = Math.max(0, at + c.dt);
        out = out.filter((k) => Math.abs(k.t - t) > KEY_TIME_EPSILON);
        out.push({id: makeId(), t, shot: copyShot(c.shot), interp: c.interp});
    }
    return sortKeys(out);
}

// ── A camera path as JSON ───────────────────────────────────────────────────

export const CAMERA_PATH_FORMAT = "ada.viewer/camera-path@1";

export interface CameraPathDoc {
    format: typeof CAMERA_PATH_FORMAT;
    name: string;
    /** The camera's shot without keys (where it stands when nothing animates it). */
    shot: CameraShot;
    keys: {t: number; position: Vec3; target: Vec3; fovDeg: number; interp: KeyInterpolation}[];
}

export function cameraPathDoc(name: string, shot: CameraShot, keys: readonly CameraKeyframe[]): CameraPathDoc {
    return {
        format: CAMERA_PATH_FORMAT,
        name,
        shot: copyShot(shot),
        keys: keys.map((k) => ({t: k.t, position: [...k.shot.position] as Vec3, target: [...k.shot.target] as Vec3, fovDeg: k.shot.fovDeg, interp: k.interp})),
    };
}

const vec3Of = (v: unknown, what: string): Vec3 => {
    if (!Array.isArray(v) || v.length < 3 || !v.slice(0, 3).every((n) => typeof n === "number" && Number.isFinite(n))) {
        throw new Error(`${what} needs three finite numbers`);
    }
    return [v[0], v[1], v[2]];
};

/** A camera path read from JSON text: its name, its shot and its keys (new ids from `makeId`).
 *  Throws, saying what is wrong, for text that is not one. */
export function parseCameraPath(text: string, makeId: () => string): {name: string; shot: CameraShot; keys: CameraKeyframe[]} {
    let doc: unknown;
    try {
        doc = JSON.parse(text);
    } catch {
        throw new Error("The file is not JSON");
    }
    const d = doc as Partial<CameraPathDoc> | null;
    if (!d || typeof d !== "object" || d.format !== CAMERA_PATH_FORMAT) throw new Error(`Not a camera path (expected format "${CAMERA_PATH_FORMAT}")`);
    if (!Array.isArray(d.keys)) throw new Error("A camera path needs a list of keys");
    const keys = d.keys.map((k, i) => {
        if (!k || typeof k.t !== "number" || !Number.isFinite(k.t) || k.t < 0) throw new Error(`Key ${i + 1} needs a time of 0 or more`);
        return {
            id: makeId(),
            t: k.t,
            shot: {position: vec3Of(k.position, `Key ${i + 1}'s position`), target: vec3Of(k.target, `Key ${i + 1}'s target`), fovDeg: clampFov(Number(k.fovDeg))},
            interp: KEY_INTERPOLATIONS.includes(k.interp) ? k.interp : "smooth",
        } satisfies CameraKeyframe;
    });
    const sorted = sortKeys(keys);
    const shot = d.shot
        ? {position: vec3Of(d.shot.position, "The shot's position"), target: vec3Of(d.shot.target, "The shot's target"), fovDeg: clampFov(Number(d.shot.fovDeg))}
        : sorted[0]
          ? copyShot(sorted[0].shot)
          : null;
    if (!shot) throw new Error("A camera path needs a shot or at least one key");
    return {name: typeof d.name === "string" && d.name.trim() ? d.name.trim() : "Imported camera", shot, keys: sorted};
}
