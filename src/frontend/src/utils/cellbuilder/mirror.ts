/**
 * Mirror geometry — pure, node-testable (no store, no scene).
 *
 * Owns: where the mirror plane sits for a given axis/mode/offset over a selection's bounds, and
 * how a box, an equipment rotation and an opening's SPACE_SIDE each reflect across it. Mirroring
 * a box about a plane at `p` on `axis`: the box's two faces on that axis swap (far becomes near),
 * so the new origin is `2p - (origin + size)`, the far face's reflection -- the size itself never
 * changes, a reflection preserves length.
 */

import {BOX_FACE_SIDES, type CellBox, type FaceSide, type Vec3} from "./snap";

/** Where the mirror plane sits, along one axis: through the selection's bounds centre/near/far
 * face, the nearest grid line to the centre, or an absolute coordinate the user typed. */
export type MirrorPlaneMode = "centre" | "min" | "max" | "grid" | "custom";

export interface MirrorBounds {
  min: Vec3;
  max: Vec3;
}

/** The union bounding box of `boxes` (each in the SAME frame -- the caller resolves structure
 * origins first); `null` for an empty list. */
export function unionBounds(boxes: readonly CellBox[]): MirrorBounds | null {
  if (!boxes.length) return null;
  const min: Vec3 = [Infinity, Infinity, Infinity];
  const max: Vec3 = [-Infinity, -Infinity, -Infinity];
  for (const b of boxes) {
    for (let a = 0; a < 3; a++) {
      min[a] = Math.min(min[a], b.origin[a]);
      max[a] = Math.max(max[a], b.origin[a] + b.size[a]);
    }
  }
  return {min, max};
}

/** Quantize to the grid step (step<=0: unchanged) -- the same rounding `snap.ts`'s `quantize`
 * uses, duplicated here (one line) so this module stays a leaf with no other cellbuilder import. */
function quantizeTo(v: number, step: number): number {
  if (!(step > 0)) return v;
  return Math.round((Math.round(v / step) * step) * 1e9) / 1e9;
}

/** The mirror plane's coordinate along `axis`, for `bounds` (null: only "custom" is meaningful;
 * every other mode falls back to `offset` alone). `offset` shifts the plane off that mode's own
 * position ("custom": the plane's absolute coordinate). */
export function mirrorPlanePosition(
  bounds: MirrorBounds | null,
  axis: 0 | 1 | 2,
  mode: MirrorPlaneMode,
  offset: number,
  gridStep: number,
): number {
  if (mode === "custom" || !bounds) return offset;
  const centre = (bounds.min[axis] + bounds.max[axis]) / 2;
  switch (mode) {
    case "min":
      return bounds.min[axis] + offset;
    case "max":
      return bounds.max[axis] + offset;
    case "grid":
      return quantizeTo(centre, gridStep) + offset;
    default:
      return centre + offset;
  }
}

/** `box` reflected across the plane at `planePosition` on `axis`: the far face becomes the near
 * one (`2p - (origin + size)`), the other two axes and the size are unchanged. */
export function mirrorBox(box: CellBox, axis: 0 | 1 | 2, planePosition: number): CellBox {
  const origin: Vec3 = [...box.origin];
  origin[axis] = 2 * planePosition - (box.origin[axis] + box.size[axis]);
  return {origin, size: [...box.size]};
}

/** `side` reflected across a plane on `axis`: flips to the opposite face when it is on that same
 * axis (its sign flips -- "the wall that was on the near side is now on the far one"); a side on
 * either of the other two axes is unaffected. */
export function mirrorSide(side: FaceSide, axis: 0 | 1 | 2): FaceSide {
  if (side.axis !== axis) return side;
  const flipped = BOX_FACE_SIDES.find((s) => s.axis === axis && s.positive !== side.positive);
  return flipped ?? side;
}

/** An opening's stored `SPACE_SIDE` ("X"/"-X"/"Y"/...; `BOX_FACE_SIDES`' label with its "+"
 * stripped) reflected across a plane on `axis`, by the same rule as `mirrorSide`. `undefined`
 * for a value that is not one of the six labels (left as it is by the caller). */
export function mirrorSpaceSide(value: string, axis: 0 | 1 | 2): string | undefined {
  const side = BOX_FACE_SIDES.find((s) => s.label.replace("+", "") === value);
  if (!side) return undefined;
  return mirrorSide(side, axis).label.replace("+", "");
}

/** An equipment's per-axis rotation (degrees) reflected across a plane on `axis`: a reflection
 * cannot change a rigid body's handedness, so the rotation about the MIRRORED axis itself is kept
 * (a turn around the plane's own normal looks the same from either side of a mirror) and the
 * other two axes' rotations are negated (around them, a mirror reverses the sense of the turn).
 * The CAD body itself is never actually mirrored (adapy has no mirrored-geometry authoring) --
 * only its placement is; say so wherever this is offered. */
export function mirrorRotation(rotation: Vec3, axis: 0 | 1 | 2): Vec3 {
  return rotation.map((v, i) => (i === axis ? v : -v)) as Vec3;
}
