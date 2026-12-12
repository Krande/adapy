// Pane geometry helpers for the partition mode, pure and node-testable:
//  * where a pane's model coordinates are in its viewport's world (what the overlays are drawn with),
//  * one camera for the three WebGPU windows without a feedback loop.

import { rollOf } from "@/utils/camera/roll";
import type { ViewportApi, ViewportCameraPose } from "@/viewport/api/viewportApi";

export type V3 = readonly [number, number, number];

/**
 * World = model + offset, for a pane. A window of its own places its model by its scene's offset
 * (`NativeScene.sceneOffset`); in the one Studio view the scene frame's offset applies, plus the
 * pane's shift along X when the panes sit side by side.
 */
export function paneOffset(sceneOffset: V3 | null, shiftX = 0): [number, number, number] {
  const o = sceneOffset ?? [0, 0, 0];
  return [o[0] + shiftX, o[1], o[2]];
}

/** The overlay matrix (column-major) that puts model coordinates where the pane draws its model. */
export function offsetMatrix(o: V3): number[] {
  return [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, o[0], o[1], o[2], 1];
}

const angleGap = (x: number, y: number) => Math.abs(Math.atan2(Math.sin(x - y), Math.cos(x - y)));

/** The same pose: eye, target, roll (compared as an angle: a viewport may keep its up square to the
 *  view or not) and field of view. */
/** A pose's roll: its own `roll` (on top of `up`), else the roll its `up` makes. */
export const poseRoll = (p: ViewportCameraPose) => rollOf(p.eye, p.target, p.up) + (p.roll ?? 0);

const near = (a: ViewportCameraPose, b: ViewportCameraPose, tol: number) =>
  [0, 1, 2].every((k) => Math.abs(a.eye[k] - b.eye[k]) <= tol && Math.abs(a.target[k] - b.target[k]) <= tol) && angleGap(poseRoll(a), poseRoll(b)) <= 1e-6 && Math.abs(a.fovDeg - b.fovDeg) < 1e-6;

/**
 * One camera across `apis`: a move in any of them -- orbit, pan, zoom, ROLL (the up vector) and field of
 * view, from any input (mouse, keys, 3D mouse, named views) -- is copied to the others. A copy comes back as a
 * camera change of the window it was copied to -- at once or a frame later -- and is recognised as
 * the pose this link set there, so it is never copied on again (no loop, no fight with the drag).
 * Returns the unlink.
 */
export function linkCameras(apis: readonly Pick<ViewportApi, "cameraPose" | "setCameraPose" | "onCameraChange" | "onCameraStep" | "setCameraFov">[]): () => void {
  const lastSet = new Map<object, ViewportCameraPose>();
  const offs = apis.map((from) =>
    (from.onCameraStep ?? from.onCameraChange)(() => {
      const pose = from.cameraPose();
      if (!pose) return;
      const tol = Math.max(1e-9, Math.hypot(pose.eye[0] - pose.target[0], pose.eye[1] - pose.target[1], pose.eye[2] - pose.target[2]) * 1e-6);
      const echo = lastSet.get(from);
      if (echo && near(echo, pose, tol)) return; // our own copy arriving
      lastSet.delete(from);
      for (const to of apis) {
        if (to === from) continue;
        const now = to.cameraPose();
        if (now && near(now, pose, tol)) continue;
        const roll = poseRoll(pose);
        lastSet.set(to, { eye: [...pose.eye], target: [...pose.target], up: [...pose.up], ...(pose.roll !== undefined ? { roll: pose.roll } : {}), fovDeg: pose.fovDeg });
        to.setCameraPose([...pose.eye], [...pose.target], roll);
        to.setCameraFov?.(pose.fovDeg);
      }
    }),
  );
  return () => offs.forEach((f) => f());
}
