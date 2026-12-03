// An animation export filmed through a scene camera (state/animation/sceneCameras.ts): while the view
// looks through one, each exported frame poses the export's camera at that camera's shot at the
// frame's moment of the playback clock -- where it stands, what it looks at, its field of view.

import type * as THREE from "three";

import {cameraById, cameraShotAt, useSceneCameras} from "@/state/animation/sceneCameras";
import {toWorld} from "@/state/animation/cameraGizmo";
import {sceneOffset} from "@/state/sceneFrameStore";

/** Pose `cam` (the export's own copy of the view camera) at the looked-through scene camera's shot
 *  at `t` seconds. False, and `cam` left as it is, when the view looks through none. */
export function poseLookedThroughCamera(cam: THREE.Camera, t: number): boolean {
    const camera = cameraById(useSceneCameras.getState().activeId);
    if (!camera) return false;
    const shot = cameraShotAt(camera, t);
    const offset = sceneOffset();
    const eye = toWorld(shot.position, offset);
    const target = toWorld(shot.target, offset);
    cam.position.set(eye[0], eye[1], eye[2]);
    cam.lookAt(target[0], target[1], target[2]);
    const perspective = cam as THREE.PerspectiveCamera;
    if (perspective.isPerspectiveCamera) {
        perspective.fov = shot.fovDeg;
        perspective.updateProjectionMatrix();
    }
    cam.updateMatrixWorld(true);
    return true;
}
