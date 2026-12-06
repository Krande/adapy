// P6 -- the clip tool: a facade over the viewer's section planes (`state/sectionStore.ts`), so the
// partition panes and the main view cut with the SAME planes, undoable with Ctrl+Z like any plane
// edit. What it adds for topology work:
//
//  * a plane through a point with any normal (the store's own `addPlane` takes an axis);
//  * "snap to face": move the active plane onto a picked planar face, facing into the model, so a
//    sweep through a stack of plates is one click per plate;
//  * "clip to selection box": a plane at the near side of the selection's bounds;
//  * the planes as plain equations for a renderer (`n . x + c = 0`, the +n side kept).
//
// No three.js.

import { sectionPlaneSlices, useSectionStore, type SectionPlane } from "@/state/sectionStore";
import { recordViewerAction } from "@/utils/scene/viewerHistory";

import { unit, type Vec3 } from "./ref";

let seq = 0;

/** The plane through `point` keeping the side `normal` points to. */
export function planeThrough(point: Vec3, normal: Vec3): { normal: [number, number, number]; constant: number } {
  const n = unit(normal);
  return { normal: [n[0], n[1], n[2]], constant: -(n[0] * point[0] + n[1] * point[1] + n[2] * point[2]) };
}

/** Add a plane through `point` (one undo step); returns its id. */
export function addClipPlane(point: Vec3, normal: Vec3, label = "Clip"): string {
  const id = `topo_clip_${++seq}`;
  const plane: SectionPlane = { id, label, enabled: true, ...planeThrough(point, normal) };
  recordViewerAction("plane-add", () => useSectionStore.setState((s) => ({ planes: [...s.planes, plane], activeId: id })), { slices: sectionPlaneSlices });
  return id;
}

/**
 * Snap the active plane (or a new one) onto a planar face: through its point, cutting away the
 * side its normal points to, so what lies behind the face is shown. Returns the plane's id.
 */
export function snapClipToFace(point: Vec3, faceNormal: Vec3): string {
  const { activeId, planes } = useSectionStore.getState();
  const flipped: Vec3 = [-faceNormal[0], -faceNormal[1], -faceNormal[2]];
  if (!activeId || !planes.some((p) => p.id === activeId)) return addClipPlane(point, flipped, "Face");
  const eq = planeThrough(point, flipped);
  recordViewerAction(
    "plane-edit",
    () => useSectionStore.setState((s) => ({ planes: s.planes.map((p) => (p.id === activeId ? { ...p, ...eq, enabled: true } : p)) })),
    { slices: sectionPlaneSlices },
  );
  return activeId;
}

/** A plane at the near side of `bounds` along `-viewDir`, keeping the selection (clip to box). */
export function clipToBox(bounds: readonly [number, number, number, number, number, number], viewDir: Vec3): string {
  const d = unit(viewDir);
  // The box corner furthest towards the eye, the plane through it facing away from the eye.
  const corner: Vec3 = [d[0] > 0 ? bounds[0] : bounds[3], d[1] > 0 ? bounds[1] : bounds[4], d[2] > 0 ? bounds[2] : bounds[5]];
  return addClipPlane(corner, d, "Box");
}

export function flipActiveClip(): void {
  const id = useSectionStore.getState().activeId;
  if (id) useSectionStore.getState().flip(id);
}

export function clearClips(): void {
  useSectionStore.getState().clearAll();
}

/** The enabled planes, as equations. */
export function clipEquations(planes: readonly SectionPlane[]): { normal: Vec3; constant: number }[] {
  return planes.filter((p) => p.enabled).map((p) => ({ normal: p.normal, constant: p.constant }));
}

/** Whether `p` survives every plane (on the kept side of all). */
export function keptByClips(p: Vec3, eqs: readonly { normal: Vec3; constant: number }[]): boolean {
  return eqs.every((e) => e.normal[0] * p[0] + e.normal[1] * p[1] + e.normal[2] * p[2] + e.constant >= 0);
}
