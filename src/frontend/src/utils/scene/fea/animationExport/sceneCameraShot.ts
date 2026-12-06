// An animation export filmed through a scene camera (state/animation/sceneCameras.ts): while the view
// looks through one, each exported frame is filmed from that camera's shot at the frame's moment of
// the playback clock -- where it stands, what it looks at, its field of view -- in the world (the
// scene's coordinates plus the scene frame's offset), as the viewport's frame capture takes it.
// No three.js: both viewports capture through the viewport interface.

import {cameraById, cameraShotAt, useSceneCameras} from "@/state/animation/sceneCameras";
import {toWorld} from "@/state/animation/cameraGizmo";
import {sceneOffset} from "@/state/sceneFrameStore";
import type {CapturePose} from "@/viewport/api/frameCapture";

/** The looked-through scene camera's pose at `t` seconds, in the world; null when the view looks
 *  through none. */
export function lookedThroughPose(t: number): CapturePose | null {
    const camera = cameraById(useSceneCameras.getState().activeId);
    if (!camera) return null;
    const shot = cameraShotAt(camera, t);
    const offset = sceneOffset();
    return {eye: toWorld(shot.position, offset), target: toWorld(shot.target, offset), fovDeg: shot.fovDeg};
}
