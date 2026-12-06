import * as THREE from "three";

import { loadedSourceGroups } from "@/state/modelState";
import { sceneOffset } from "@/state/sceneFrameStore";
import { requestRender } from "@/state/perfStore";
import { sideBySideOffsetX } from "@/utils/cellbuilder/sideBySide";
import { activeViewport, onModelLoaded, type ViewportApi } from "@/viewport/api/viewportApi";

// Side-by-side procedural view: draw the compiled result group beside the
// editable topology instead of on top of it. A single scene, one camera — only
// the (non-interactive) result group moves, so picking, gizmos and the
// cellbuilder keep working exactly as before (the topology stays at the model
// origin). This is the offset half of the "edit topology → see the result live"
// loop; the recompile side is store.compilePreview().

/** Offset a loaded result source to sit just past the +X edge of the topology,
 * or return it to the shared origin. The shift puts the result's LEFT edge past
 * the topology's RIGHT edge plus an aisle (see sideBySideOffsetX), so the two
 * clear each other whatever their spans — including the common case where the
 * topology is authored from the origin outward and the compiled result is
 * centred on it, which a width-only formula could not separate.
 * Idempotent: the position is assigned absolutely, so re-applying after a
 * recompile or a repeated toggle never drifts.
 *
 * `group` here is the WRAPPER `setupModelLoader.ts` registers as the loaded
 * source (`modelGroup`) — not the glTF scene itself. The scene's recentring
 * translation is already baked into the CHILD (`gltf_scene.position`, added
 * once at load time); the wrapper's own neutral position is always [0, 0, 0].
 * An earlier version of this set the wrapper's "off"/overlay x to the
 * translation itself (`baseX`) — on top of the SAME translation the child
 * already carries, doubling the shift (the compiled result ended up offset
 * by its own recentring a second time, while a server-loaded result, which
 * never had this wrapper touched, stayed correctly aligned). Topology's own
 * edge (`topologyMaxX`, model space, no translation) and the result's own
 * measured edge below are both kept in that SAME model-space frame — the
 * translation cancels out of the offset either way, so side-by-side's own
 * numeric result is unaffected by this fix; only "off"/overlay's neutral
 * (0, not baseX) changes. */
export function applySideBySideOffset(
  sourceName: string,
  on: boolean,
  topologyMaxX = 0,
): void {
  const group = loadedSourceGroups.get(sourceName);
  if (!group) {
    // No three.js group: the three.js-free viewport, which holds its models itself.
    sideBySideOnViewport(sourceName, on, topologyMaxX);
    return;
  }
  if (!on) {
    group.position.x = 0;
    requestRender();
    return;
  }
  // Measure the result in MODEL space (the same frame `topologyMaxX` is in): the box is
  // world-space at the group's current position, and the child's own translation is baked
  // into it too (see the function's own header) — subtracting both the wrapper's current x
  // AND the scene's translation gives the geometry's span relative to the model's own
  // (untranslated) origin, stable across repeated toggles and whatever the current
  // recentring happens to be.
  const baseX = sceneOffset()?.[0] ?? 0;
  const box = new THREE.Box3().setFromObject(group);
  const resultMinX = box.min.x - group.position.x - baseX;
  const resultWidth = box.max.x - box.min.x;
  group.position.x = sideBySideOffsetX(topologyMaxX, resultMinX, Math.max(topologyMaxX, resultWidth));
  requestRender();
}

/** Draw the model loaded from `sourceName` moved `dx` along X from where it was placed, on either
 *  viewport (absolute, so re-applying never drifts): the partition mode's panes side by side.
 *  False when no such model is on screen. */
export function shiftSourceX(sourceName: string, dx: number, viewport: Pick<ViewportApi, "shiftSource"> | null = activeViewport()): boolean {
  const group = loadedSourceGroups.get(sourceName);
  if (group) {
    group.position.x = dx;
    requestRender();
    return true;
  }
  return !!viewport?.shiftSource?.(sourceName, [dx, 0, 0]);
}

/** Models asked to be placed before the viewport had them, by source name: the wait to drop. */
const waiting = new Map<string, () => void>();

/** The same placement on a viewport that keeps its models itself (`ViewportApi.shiftSource`): the
 *  model moved along X from where it was placed, by the same offset. A model still on its way (that
 *  viewport loads it a moment after it is fetched) is placed when it arrives. */
export function sideBySideOnViewport(
  sourceName: string,
  on: boolean,
  topologyMaxX = 0,
  viewport: Pick<ViewportApi, "shiftSource" | "sourceOrigin"> | null = activeViewport(),
): boolean {
  waiting.get(sourceName)?.();
  waiting.delete(sourceName);
  if (!viewport?.shiftSource) return false;
  const place = (): boolean => {
    // Back where it was placed, which also says where that is.
    const box = viewport.shiftSource!(sourceName, [0, 0, 0]);
    if (!box) return false;
    if (!on) return true;
    const origin = viewport.sourceOrigin(sourceName) ?? [0, 0, 0];
    const resultMinX = box[0] - origin[0];
    const resultWidth = box[3] - box[0];
    viewport.shiftSource!(sourceName, [sideBySideOffsetX(topologyMaxX, resultMinX, Math.max(topologyMaxX, resultWidth)), 0, 0]);
    return true;
  };
  if (place() || !on) return true;
  const off = onModelLoaded((info) => {
    if (info.sourceName !== sourceName) return;
    off();
    waiting.delete(sourceName);
    place();
  });
  waiting.set(sourceName, off);
  return true;
}
