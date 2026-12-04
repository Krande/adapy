// What a scene camera looks like in the view: a frustum -- four lines from where it stands to the
// corners of the picture it takes, that picture's frame at a distance, and a mark on its top edge
// that says which way is up -- sized by its field of view. Plain numbers, no three.js.

import {cameraBasis} from "@/utils/gizmo/cameraPose";

import type {CameraShot} from "./cameraKeyframes";

/** The frustum's line segments (six numbers each) for a picture `aspect` wide per unit of height,
 *  its frame `depth` in front of the camera. */
export function frustumSegments(shot: CameraShot, depth: number, aspect = 16 / 9): Float32Array {
    const {right, up, forward} = cameraBasis({position: shot.position, target: shot.target});
    const halfH = depth * Math.tan(((shot.fovDeg || 50) * Math.PI) / 360);
    const halfW = halfH * (aspect > 0 ? aspect : 16 / 9);
    const o = shot.position;
    const at = (a: number, b: number): number[] => [0, 1, 2].map((k) => o[k] + forward[k] * depth + right[k] * a * halfW + up[k] * b * halfH);
    const corners = [at(-1, -1), at(1, -1), at(1, 1), at(-1, 1)];
    const top = [0, 1, 2].map((k) => o[k] + forward[k] * depth + up[k] * halfH * 1.35);
    const out: number[] = [];
    for (const c of corners) out.push(...o, ...c);
    for (let i = 0; i < 4; i++) out.push(...corners[i], ...corners[(i + 1) % 4]);
    // The up mark: a triangle on the frame's top edge.
    const l = at(-0.3, 1), r = at(0.3, 1);
    out.push(...l, ...top, ...top, ...r);
    return new Float32Array(out);
}

/** How far from a camera its frustum's frame is drawn: a tenth of the distance to what it looks
 *  at, no less than `min`. */
export function frustumDepth(shot: CameraShot, min = 1e-3): number {
    const d = Math.hypot(shot.target[0] - shot.position[0], shot.target[1] - shot.position[1], shot.target[2] - shot.position[2]);
    return Math.max(min, Math.min(0.25 * d, Math.max(0.1 * d, 0.5)));
}

/** The world point (scene + offset) of a scene point. */
export const toWorld = (p: readonly number[], offset: readonly number[] | null): [number, number, number] =>
    offset ? [p[0] + offset[0], p[1] + offset[1], p[2] + offset[2]] : [p[0], p[1], p[2]];

/** The scene point of a world point. */
export const toScene = (p: readonly number[], offset: readonly number[] | null): [number, number, number] =>
    offset ? [p[0] - offset[0], p[1] - offset[1], p[2] - offset[2]] : [p[0], p[1], p[2]];
