// A view rolled about its direction, as plain numbers: the camera's up axis is the world's up turned by
// `roll` radians about the unit view direction (target - eye), right-handed. Positive roll turns the
// picture counter-clockwise on screen. The one rule for every viewport; no three.js.

export type Vec3 = [number, number, number];

/** The rolled up axis, written to `out`. The world's up when there is no roll or no view direction. */
export function rolledUpAxis(
    eye: ArrayLike<number>,
    target: ArrayLike<number>,
    worldUp: ArrayLike<number>,
    roll: number,
    out: Vec3 = [0, 0, 0],
): Vec3 {
    const vx = worldUp[0], vy = worldUp[1], vz = worldUp[2];
    out[0] = vx;
    out[1] = vy;
    out[2] = vz;
    if (roll === 0) return out;
    const dx = target[0] - eye[0], dy = target[1] - eye[1], dz = target[2] - eye[2];
    const l = Math.hypot(dx, dy, dz);
    if (!(l > 0)) return out;
    const kx = dx / l, ky = dy / l, kz = dz / l;
    const c = Math.cos(roll), s = Math.sin(roll);
    const dot = (kx * vx + ky * vy + kz * vz) * (1 - c);
    // Rodrigues: v c + (k x v) s + k (k . v)(1 - c).
    out[0] = vx * c + (ky * vz - kz * vy) * s + kx * dot;
    out[1] = vy * c + (kz * vx - kx * vz) * s + ky * dot;
    out[2] = vz * c + (kx * vy - ky * vx) * s + kz * dot;
    return out;
}

/**
 * The roll (radians) that `rolledUpAxis` turns `worldUp` by to give a camera with up `up`: the signed
 * angle, about the view direction, from world up to the camera's up (both taken square to the
 * view). 0 when the view runs along world up (no roll is defined there).
 */
export function rollOf(eye: ArrayLike<number>, target: ArrayLike<number>, up: ArrayLike<number>, worldUp: ArrayLike<number> = [0, 0, 1]): number {
    const dx = target[0] - eye[0], dy = target[1] - eye[1], dz = target[2] - eye[2];
    const l = Math.hypot(dx, dy, dz);
    if (!(l > 0)) return 0;
    const k = [dx / l, dy / l, dz / l];
    const square = (v: ArrayLike<number>): number[] | null => {
        const d = v[0] * k[0] + v[1] * k[1] + v[2] * k[2];
        const w = [v[0] - d * k[0], v[1] - d * k[1], v[2] - d * k[2]];
        const n = Math.hypot(w[0], w[1], w[2]);
        return n > 1e-9 ? [w[0] / n, w[1] / n, w[2] / n] : null;
    };
    const a = square(worldUp);
    const b = square(up);
    if (!a || !b) return 0;
    const cx = a[1] * b[2] - a[2] * b[1], cy = a[2] * b[0] - a[0] * b[2], cz = a[0] * b[1] - a[1] * b[0];
    return Math.atan2(cx * k[0] + cy * k[1] + cz * k[2], a[0] * b[0] + a[1] * b[1] + a[2] * b[2]);
}