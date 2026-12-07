// The three.js-free viewport's camera as ViewportApi.cameraPose reports it, from the renderer's own
// camera: eye, target, the WORLD's up (what a 3D mouse turns and tilts about) and the view's roll
// about its direction -- read from the renderer's camera up, so a rolled view (the 3D mouse's roll)
// reports its roll and a camera link copies it. Pure.

import {rollOf} from "@/utils/camera/roll";
import type {ViewportCameraPose} from "@/viewport/api/viewportApi";

export const WORLD_UP = [0, 0, 1] as const;

export function nativeViewPose(camera: {eye: ArrayLike<number>; target: ArrayLike<number>; up: ArrayLike<number>; fov: number}): ViewportCameraPose {
    const eye: [number, number, number] = [camera.eye[0], camera.eye[1], camera.eye[2]];
    const target: [number, number, number] = [camera.target[0], camera.target[1], camera.target[2]];
    return {eye, target, up: [...WORLD_UP], roll: rollOf(eye, target, camera.up, WORLD_UP), fovDeg: camera.fov};
}
