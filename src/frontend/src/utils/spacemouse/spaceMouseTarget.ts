// Which view the 3D mouse moves: the one the viewer's keys act on (`viewport/api/inputTarget.ts`) --
// the viewport on screen, or a view something names, such as a partition pane window. The one driver
// (`components/viewer/sceneHelpers/spaceMousePoseDriver.ts`) asks here every frame.
//
// Dependency-free (types only): node-testable.

import { hasInputTarget, inputTargetOr, setInputTarget } from "@/viewport/api/inputTarget";
import type { ViewportApi } from "@/viewport/api/viewportApi";

/** The same target as the keys: see `setInputTarget`. */
export const setSpaceMouseTarget = setInputTarget;
export const hasSpaceMouseTarget = hasInputTarget;

/** The view the 3D mouse moves now: the named one, else `onScreen`; null for a three.js viewport,
 *  which drives its own controls (ThreeCanvas). */
export function spaceMouseTarget(onScreen: ViewportApi): ViewportApi | null {
  const v = inputTargetOr(onScreen);
  return !v || v.kind === "three" ? null : v;
}
