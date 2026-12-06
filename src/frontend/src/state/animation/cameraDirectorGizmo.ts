// The selected scene camera's move / turn gizmo: the one a plugin's placed camera has
// (plugins/sceneCamera.ts `CameraPlacement`: G moves, R turns, X / Y / Z lock an axis, Enter or
// Escape ends), attached to the viewport on screen. Loaded with the first camera edited.

import {CameraPlacement} from "@/plugins/sceneCamera";
import {pageEnv} from "@/plugins/sceneBox";
import type {ViewportApi} from "@/viewport/api/viewportApi";

import type {CameraShot} from "./cameraKeyframes";
import type {GizmoOptions} from "./cameraDirector";

export function placeSceneCameraGizmo(viewport: ViewportApi, options: GizmoOptions): {set(shot: CameraShot): void; end(): void} {
    let quiet = false;
    const placement = new CameraPlacement(
        {
            position: options.shot.position,
            target: options.shot.target,
            color: options.color,
            onChange: (pose) => {
                if (!quiet) options.onChange(pose.position, pose.target);
            },
            onEnd: () => options.onEnd(),
        },
        "core:scene-camera-gizmo",
    );
    placement.attach(pageEnv(viewport));
    placement.onUserEnd = () => placement.detach();
    return {
        set: (shot) => {
            quiet = true;
            try {
                placement.set({position: shot.position, target: shot.target});
            } finally {
                quiet = false;
            }
        },
        end: () => placement.detach(),
    };
}
